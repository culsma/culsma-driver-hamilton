"""Prepare a mode-bound VENUS method from the existing typed batch.

Used by normal batch execution and by isolated official acceptance exports.
No magnet power command exists: retention is a plate location and a wait.
"""
from culsma_driver_hamilton.hardware_profile_models import HamiltonGripSide
from culsma_driver_hamilton.instruments.plate_transport.exchange_library import INCLUDE, exchange_library
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
from copy import deepcopy
from dataclasses import asdict, replace
import json

from culsma_driver_hamilton.execution_batch_models import HamiltonExecutionBatchIntent, PreparedHamiltonExecutionBatch, execution_batch_trace_step_id
from culsma_driver_hamilton.operations.sdk_notice import sdk_notice
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.models import MethodPreparationError
from .sequence import MagnetMove, MagnetWait, MagnetSequence
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_number, hsl_string
from culsma_driver_hamilton.instruments.plate_transport.method import HamiltonTransportMethodInteractor
from culsma_driver_hamilton.instruments.magnet.layout import HamiltonPassiveMagnetLayoutInteractor
from culsma_driver_hamilton.instruments.plate_transport.deck_method import HamiltonDeckTransportMethodInteractor


class HamiltonPassiveMagnetMethodInteractor:
    def __init__(self, device):
        self.device = device
        self.geometry = HamiltonPassiveMagnetLayoutInteractor(device.preparer.layout)
        self.mounted = device.mounted
        self.deck_transport = None
        if self.mounted:
            profiles = device.hardware.profiles
            handling = profiles.handling(self.mounted.plate_model, 'iswap', HamiltonGripSide.SHORT, self.mounted.native_angle_deg)
            self.deck_transport = HamiltonDeckTransportMethodInteractor(handling, profiles)

    @property
    def endpoint(self):
        return self.mounted.endpoint if self.mounted else self.geometry.dock_id

    def transfer_fragment(self, fragment, plate):
        """Redirect the same plate identity to its native mounted address."""
        return replace(fragment, sequences=tuple(
            replace(seq, position=replace(seq.position, labware_id=self.endpoint))
            if seq.position.labware_id == plate else seq for seq in fragment.sequences))

    def transfer_profiles(self, settings, operations):
        if not self.mounted:
            return {}
        from culsma_driver_hamilton.instruments.pipetting.hardware import transfer_profiles
        return transfer_profiles(self.device.configuration, self.device.hardware, settings, operations)

    def clearance_profiles(self, operations, routed, tip_profiles):
        selections = {}
        if not self.mounted:
            return selections
        from culsma_driver_hamilton.hardware_profile_models import HamiltonHardwareProfileRef
        from culsma_driver_hamilton.interactors.layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor
        exporter = self.device.preparer.layout.layout
        snapshot = HamiltonLayoutSnapshotInteractor(exporter.archive, exporter.repository)
        for op, on_support in zip(operations, routed, strict=True):
            intent = op.intent
            if intent.step_id not in tip_profiles:
                continue
            addresses = {b.reference.container_id: b.labware for b in op.bindings}
            vessels = (intent.target, *(a.source for a in intent.aliquots))
            plate_names = sorted({addresses[v.container_id] for v in vessels}
                                 & set(self.device.magnetic.settings['labware']))
            if plate_names:
                tips = tip_profiles[intent.step_id][self.mounted.plate_model]
                tips = tips if isinstance(tips, list) else [tips]
                candidates = [self.device.hardware.clearance(replace(self.mounted, home=plate_names[0]),
                    on_support, HamiltonHardwareProfileRef(**tip), snapshot) for tip in tips]
                selections[intent.step_id] = self.combine_clearances(candidates)
                if not on_support:
                    selections[intent.step_id]['endpoints'] = plate_names
        return selections

    def combine_clearances(self, candidates):
        """Use the joint raised envelope when one statement uses several tip models."""
        if not candidates or len({(c['rack_path'], c['endpoint']) for c in candidates}) != 1:
            raise MethodPreparationError('HAM_HARDWARE_CLEARANCE_CONFLICT',
                                         'Selected tips require incompatible native vessel definitions')
        selected = deepcopy(candidates[0])
        if len(candidates) > 1:
            selected['tip_clearances'] = deepcopy(candidates)
        traverses = [c['pipette_traverse'] for c in candidates if 'pipette_traverse' in c]
        if traverses:
            selected['pipette_traverse'] = {key: max(t[key] for t in traverses) for key in traverses[0]}
        return selected

    def placement_report(self, tip_profiles, clearances):
        report = {**asdict(self.mounted), 'handling': asdict(self.deck_transport.reference),
                  'tip_profiles_by_step': tip_profiles, 'clearance_by_step': clearances}
        # Preserve the single-tip reference for existing receipt readers.
        selected = {ref['id']: ref for matches in tip_profiles.values() for value in matches.values()
                    for ref in (value if isinstance(value, list) else [value])}
        if len(selected) == 1:
            report['tip'] = next(iter(selected.values()))
        return report

    def validate_operations(self, step_id, operations, *, allow_processing=False):
        kinds, routed, _ = self.plan_operations(step_id, operations, allow_processing=allow_processing)
        return kinds, routed

    def initial_condition(self, operations):
        """A reloaded method may inherit a reviewed plate with a matching release."""
        condition = operations[0].description.get('initial_condition')
        if condition is None:
            return None
        release = next((op for op in operations if hasattr(op.intent, 'targets')
                        and getattr(op.intent, 'producer_step_id', None)), None)
        if (not isinstance(condition, dict) or release is None
                or condition.get('kind') != 'magnetic_field'
                or condition.get('release_kind') != 'driver_managed_removal'
                or condition.get('module_id') != self.device.magnetic.settings['module_id']
                or condition.get('producer_step_id') != release.intent.producer_step_id
                or condition.get('targets') != [t.container_id for t in release.intent.targets]):
            raise MethodPreparationError('HAM_MAGNETIC_PRODUCER_REQUIRED', 'Retained plate and release must match')
        return release

    def plan_operations(self, step_id, operations, *, allow_processing=False):
        sequences = {}
        d = self.device
        ids = [op.intent.step_id for op in operations]
        if (not ids or len(set(ids)) != len(ids)
                or not isinstance(step_id, str) or not step_id or step_id in ids
                or d.magnetic.settings is None or d.motion.settings is not None):
            raise MethodPreparationError('HAM_MAGNETIC_BATCH_INVALID', 'Distinct magnetic operations required')
        bindings = d.execution_batches.transfer_inputs(operations[0].bindings)
        producer, active, routed, kinds = None, False, [], []
        retained_targets = set()
        initial = self.initial_condition(operations)
        if initial:
            producer, active = initial.intent.producer_step_id, True
            retained_targets = {t.container_id for t in initial.intent.targets}
        for op in operations:
            intent = op.intent
            if d.execution_batches.transfer_inputs(op.bindings) != bindings:
                raise MethodPreparationError('HAM_BATCH_BINDINGS_CHANGED', 'Frozen binding map required')
            if hasattr(intent, 'aliquots'):
                requested = d.magnetic.transfer(intent)
                indexed = {b.reference.container_id: b for b in op.bindings}
                if requested is not None:
                    if not active or requested != producer or any(
                            a.source.container_id not in retained_targets for a in intent.aliquots):
                        raise MethodPreparationError('HAM_MAGNETIC_PRODUCER_REQUIRED',
                            'Supernatant must come from the active magnetic separation')
                    target = indexed[intent.target.container_id]
                    if any((indexed[a.source.container_id].labware, indexed[a.source.container_id].well)
                           == (target.labware, target.well) for a in intent.aliquots):
                        raise MethodPreparationError('HAM_MAGNETIC_TRANSFER_SAME_WELL',
                            'Supernatant removal requires a distinct destination well')
                elif active:
                    raise MethodPreparationError('HAM_MAGNETIC_RETAINED_TRANSFER', 'Only producer-bound supernatant removal is supported while docked')
                routed.append(active)
                kinds.append('transfer')
            else:
                if getattr(intent, 'capability', None) != 'magnetic_separation' and not hasattr(intent, 'producer_step_id'):
                    if allow_processing and not active and getattr(intent, 'capability', None) in ('thermal_hold', 'orbital_shake', 'centrifuge'):
                        routed.append(False)
                        kinds.append('processing')
                        continue
                    raise MethodPreparationError('HAM_MAGNETIC_BATCH_OPERATION_UNSUPPORTED', 'Processing must occur outside magnetic retention')
                commands = d.magnetic.commands(d.magnetic.convert(intent), op.bindings)
                sequences[intent.step_id] = MagnetSequence.plan(commands, self.endpoint)
                release = commands[0]['kind'] == 'magnetic_remove'
                if release:
                    if (not active or commands[0]['producer'] != producer
                            or {t.container_id for t in intent.targets} != retained_targets):
                        raise MethodPreparationError('HAM_MAGNETIC_PRODUCER_REQUIRED', 'Release must match the active retention')
                    active, producer = False, None
                else:
                    if active:
                        raise MethodPreparationError('HAM_MAGNETIC_ALREADY_RETAINED', 'Plate is already on the magnet')
                    active, producer = True, intent.step_id
                    retained_targets = {t.container_id for t in intent.targets}
                routed.append(False)
                kinds.append('magnetic_release' if release else 'magnetic_separation')
        if active or (initial is None and 'magnetic_separation' not in kinds):
            raise MethodPreparationError('HAM_MAGNETIC_RELEASE_REQUIRED', 'Candidate must return the plate before completion')
        return kinds, routed, sequences

    def prepare(self, step_id, operations, carrier_id, site_id, definition_reference=None):
        d = self.device
        operations = d.execution_batches.freeze_bindings(operations)
        kinds, routed, sequences = self.plan_operations(step_id, operations)
        d.execution_batches.require_station_methods(operations)
        plates = self.operation_plates(operations, kinds)
        plate = next(plates[op.intent.step_id] for op, kind in zip(operations, kinds) if kind in ('magnetic_separation', 'magnetic_release'))
        layout = None
        if not self.mounted:
            layout = self.geometry.execute(d.configuration['layout'], d.configuration['execution']['waste'],
                plate, carrier_id, site_id, definition_reference)
        transfers = [d.convert_intent(op.intent) for op, kind in zip(operations, kinds) if kind == 'transfer']
        compilation = None
        clearances = {}
        tip_profiles = {}
        if transfers:
            d.require_tip_source()
            declarations, physical = d.execution_batches.transfer_inputs(operations[0].bindings)
            settings = d.tip_state.preparation_settings()
            program = {'operation_order': tuple(op.intent.step_id for op in operations),
                       'transfers': [asdict(t) for t in transfers], 'containers': declarations,
                'material_snapshots': [], 'well_positions': deepcopy(d.configuration['well_positions'])}
            if operations[0].description.get('channel_batches',{}).get('batches'):
                program['channel_batches']=operations[0].description['channel_batches']
            tip_profiles = self.transfer_profiles(settings, operations)
            clearances = self.clearance_profiles(operations, routed, tip_profiles)
            from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import batch_selection
            aspiration = batch_selection(d.transfer_assessor, operations, routed)
            compilation, candidate, _ = d.preparer.compile(program, d.execution_layout(clearances), settings, physical,
                clearances=clearances, aspiration=aspiration,
                mounted_steps={op.intent.step_id for op, occupied in zip(operations, routed, strict=True) if occupied})
            if self.mounted:
                layout = candidate
        elif self.mounted:
            layout = d.preparer.layout.execute(d.execution_layout(), d.configuration['execution']['waste'])
        artifacts = self.emit(operations, kinds, routed, layout, compilation, sequences)
        ids = tuple(op.intent.step_id for op in operations)
        count = compilation.final_planning_context.next_tip_index if compilation else 0
        from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
        channel_summary=HamiltonMultichannel().execution_summary(next(a.content.decode() for a in artifacts
            if a.name=='execution_batch_generated.hsl'), artifacts)
        report = {'channel_execution':channel_summary, 'entrypoint': 'execution_batch_generated.hsl', 'operation_kind': 'execution_batch',
            'member_step_ids': list(ids), 'operation_kinds': kinds, 'tip_load_id': d.tip_load_id,
            'planned_tip_consumption': count, 'feedback_scope': 'batch', 'execution': 'not_submitted',
            'simulation_fidelity': HamiltonExecutionContext(d.configuration['mode']).fidelity(), 'vendor_validation': 'not_performed',
            'physical_execution_supported': True, 'physical_transport': d.configuration['mode'] == 'physical',
            'requests': [{'step_id': op.intent.step_id, 'kind': kind, 'intent': asdict(op.intent)}
                for op, kind in zip(operations, kinds)]}
        if compilation:
            report.update(compilation.report_values())
            report.update(d.preparer.tip_selection_report(compilation))
            if 'tip_methods' in d.configuration['execution']:
                report['tip_stock_fingerprint'] = d.tip_stock_fingerprint()
        if self.mounted:
            report.update(magnet_model=self.mounted.support_model, mounted_placement=self.placement_report(tip_profiles, clearances))
        else:
            report.update(magnet_model=self.geometry.model, magnet_definition_sha256=self.geometry.definition_sha256)
        return PreparedHamiltonExecutionBatch(HamiltonExecutionBatchIntent(step_id, ids), artifacts, report,
            d.revision, d.configuration['mode'], d.tip_resource, count, d.next_tip_index, None, None)

    def records(self):
        # Reuse only generic native IPG commands. No HiG firmware or geometry.
        records = {r['phase']: r for r in HamiltonTransportMethodInteractor().profile()['records']}
        if self.deck_transport:
            return {'INITIALIZE': records['INITIALIZE'], **self.deck_transport.records()}
        return {name: records[name] for name in ('INITIALIZE', 'GET_E4', 'PUT_E4', 'PARK_FINAL')}

    def route(self, source, target, records):
        if self.deck_transport:
            return self.deck_transport.route(source, target)
        lines = [f'SetRoute({hsl_string(source)},{hsl_string(target)});']
        for name in ('GET_E4', 'PUT_E4', 'PARK_FINAL'):
            r = records[name]
            lines += [f'stepResults=ML_STAR._{r["command"]}("{r["guid"]}");',
                f'Trace("[CULSMA_MAGNET] {name} returned");']
        return lines

    def operation_plates(self, operations, kinds):
        result = {}
        initial = self.initial_condition(operations)
        active = self.device.magnetic.operation_plate(initial.intent, initial.bindings) if initial else None
        for op, kind in zip(operations, kinds, strict=True):
            if kind in ('magnetic_separation', 'magnetic_release'):
                active = self.device.magnetic.operation_plate(op.intent, op.bindings)
            result[op.intent.step_id] = active
            if kind == 'magnetic_release':
                active = None
        return result

    def render(self, actions, records, step_id, *, clock=None, abort=None):
        lines = []
        for action in actions:
            if isinstance(action, MagnetMove):
                lines += self.route(action.source, action.destination, records)
            elif isinstance(action, MagnetWait):
                if clock is None:
                    lines += [f'if(magneticTimer.SetTimer({hsl_number(action.seconds)})!=hslTrue) {{ {abort} }}',
                              f'if(magneticTimer.WaitTimer(hslFalse)!=hslTrue) {{ {abort} }}']
                else:
                    lines += [f'Check("MAGNET_TIMER",batchTimer.SetTimer({clock.seconds(action.seconds, step_id)}));',
                              'Check("MAGNET_WAIT",batchTimer.WaitTimer(hslFalse));']
            else:
                raise TypeError(type(action).__name__)
        return lines

    def emit(self, operations, kinds, routed, layout, compilation, sequences):
        records = self.records()
        artifacts = [a for a in layout.artifacts if a.name.endswith(('.lay', '.res', '.json'))]
        header = ['// Passive magnet candidate; software simulation only.' if self.device.configuration['mode'] == 'simulation' else '// Passive magnet hardware method.', '#define INCLUDED_FROM_METHOD 1',
            'global device ML_STAR ("layout_generated.lay","ML_STAR",hslTrue);',
            'variable stepResults[];']
        if self.deck_transport:
            artifacts.extend(exchange_library())
            header.insert(2, INCLUDE)
            header += self.deck_transport.declarations()
        else:
            header += ['sequence l_seqSource;', 'sequence l_seqTarget;',
                HamiltonTransportMethodInteractor.long_grip_declaration()]
        fragments = {}
        channel_skipped=set()
        if compilation:
            artifacts.extend(compilation.report_artifacts())
            from culsma_driver_hamilton.instruments.pipetting.monitoring import HamiltonPipettingMonitoringEmitter
            monitoring = HamiltonPipettingMonitoringEmitter()
            monitored_fragments = []
            if compilation.profile.monitoring.enabled:
                header += monitoring.headers()
            from culsma_driver_hamilton.instruments.pipetting.catalog import method_includes, method_libraries
            directory, libraries, entries = method_libraries(compilation.artifacts)
            artifacts.extend(libraries)
            header += method_includes(directory, (e['name'] for e in entries.values()
                if (compilation.profile.head96 or not e['function'].startswith('Head96'))
                and (e['function'] != 'MountedTraverse' or any(f.pipette_traverse for f in compilation.fragments))), compilation.profile.monitoring)
            routes = {op.intent.step_id: route for op, route in zip(operations, routed)}
            for fragment in compilation.fragments:
                if routes[fragment.plan.step_id]:
                    fragment = self.transfer_fragment(fragment, self.operation_plates(operations, kinds)[fragment.plan.step_id])
                monitored_fragments.append(fragment)
                if not compilation.profile.channel_batches:
                    declarations, body = self.device.execution_batches.transfer_fragment(
                        fragment, entries, compilation.profile, cleanup=bool(self.deck_transport))
                    header += declarations
                    fragments[fragment.plan.step_id] = body
            contract=monitoring.contract(monitored_fragments, compilation.profile)
            if compilation.profile.channel_batches:
                from culsma_driver_hamilton.instruments.pipetting.channel_batch_emission import HamiltonChannelBatchEmission
                declarations,fragments,channel_skipped,contract=HamiltonChannelBatchEmission().render_transfer_groups(
                    monitored_fragments,compilation.profile,entries,self.device.preparer.compiler.emitter.serializer,
                    cleanup=bool(self.deck_transport), placements=layout.placements)
                header+=declarations
            artifacts.append(contract)
        elif self.deck_transport:
            header += ['namespace CulsmaPipetting {', '}']
        header += ['namespace _Method {', 'variable nativeError(0);', 'timer magneticTimer;']
        if self.deck_transport:
            header += self.deck_transport.route_function()
            header += ['variable transportOpen(hslFalse);',
                'function Cleanup() void { if(transportOpen==hslTrue) { transportOpen=hslFalse; TRANSPORTCONTROLLER::_ExitLibrary(); } }']
        else:
            header += ['function SetRoute(string source,string target) void {',
                'sequence emptySequence; l_seqSource=emptySequence; l_seqTarget=emptySequence;',
                'l_seqSource.Add(source,"A1"); l_seqTarget.Add(target,"A1");',
                'l_seqSource.SetCurrentPosition(1); l_seqSource.SetMax(1);',
                'l_seqTarget.SetCurrentPosition(1); l_seqTarget.SetMax(1); }']
        main_header = ['method main() void { onerror goto FAILED;',
            HamiltonExecutionContext(self.device.configuration['mode']).guard('SIMULATION_REQUIRED'),
            f'Trace("[CULSMA_MAGNET] MODE_GUARD venus_simulation={int(self.device.configuration["mode"] == "simulation")}");']
        r = records['INITIALIZE']
        body = ['TRANSPORTCONTROLLER::_InitLibrary(); transportOpen=hslTrue;'] if self.deck_transport else []
        body += [f'stepResults=ML_STAR._{r["command"]}("{r["guid"]}");']
        abort = 'Cleanup(); abort;' if self.deck_transport else 'abort;'
        step_functions = []
        function_index = 0
        for op, kind in zip(operations, kinds):
            if op.intent.step_id in channel_skipped:
                continue
            intent = op.intent
            step_start = len(body)
            trace_step_id = execution_batch_trace_step_id(intent, kind)
            body += [f'Trace({hsl_string("[CULSMA_BATCH] STEP_BEGIN " + trace_step_id)});']
            if kind == 'transfer':
                body += fragments[intent.step_id]
            else:
                body += self.render(sequences[intent.step_id], records, intent.step_id, abort=abort)
            body += [f'Trace({hsl_string("[CULSMA_BATCH] STEP_RETURNED " + trace_step_id)});']
            # Match the general batch emitter: a magnetic workflow can expand
            # into thousands of statements even with few protocol operations.
            # Keep each operation out of VENUS's main statement list.
            name = f'ExecuteStep{function_index}'
            function_index += 1
            step_functions += [f'function {name}() void {{', *body[step_start:], '}']
            body[step_start:] = [f'{name}();']
        header += step_functions + main_header
        if self.deck_transport:
            body += ['Cleanup();']
        body += ['Trace("[CULSMA] BODY_RETURNED;"); return;', 'FAILED: {} nativeError=err.GetId(); onerror goto 0;',
            f'Trace("[CULSMA] BODY_ERROR native_error=",nativeError); {abort}', '}', '}']
        hsl = make_hsl_artifact('execution_batch_generated.hsl', sdk_notice() + header + body, generation_time='2026-10-31 00:00')
        return (hsl, self.device.execution_batches.stp(records), *artifacts)
