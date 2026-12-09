"""Compose typed operations into one mode-specific method with shared sessions."""
from culsma_driver_hamilton.instruments.plate_transport.exchange_library import INCLUDE, exchange_library
from ..execution_context import HamiltonExecutionContext
from copy import copy, deepcopy
from dataclasses import asdict, is_dataclass, replace
from hashlib import sha256
import json
import zlib

from ..execution_batch_models import HamiltonExecutionBatchIntent, PreparedHamiltonExecutionBatch, execution_batch_trace_step_id
from ..models import MethodArtifact, MethodPreparationError
from ..operations import ResolvedContainerRef
from ..processing_models import HamiltonCentrifugeIntent, HamiltonThermalHoldIntent, HamiltonOrbitalShakeIntent
from ..operations.sdk_notice import sdk_notice
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.instruments.plate_transport.method import HamiltonTransportMethodInteractor
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string, hsl_number
from culsma_driver_hamilton.instruments.incubator.environment import HamiltonCytomatEnvironmentInteractor
from culsma_driver_hamilton.instruments.heater_shaker.parallel import HamiltonHHSParallelInteractor


class HamiltonBatchPreparationInteractor:
    """Validate prepared artifacts locally, without commissioning standalone methods."""

    def validate(self, prepared):
        if any(sha256(a.content).hexdigest() != a.sha256 for a in prepared.artifacts):
            raise MethodPreparationError('HAM_BATCH_ARTIFACT_CHANGED', 'Artifact hash mismatch')



class HamiltonExecutionBatchInteractor:
    def __init__(self, device):
        self.device = device
        self.preparations = {}

    def require_station_methods(self, operations):
        if any(getattr(op, 'method', None) is not None for op in operations):
            raise MethodPreparationError('HAM_STEP_PROFILE_UNSUPPORTED', 'Step method bindings have been retired')

    def fingerprint(self, prepared):
        return sha256(json.dumps({'intent': asdict(prepared.intent), 'report': prepared.report,
            'revision': prepared.configuration_revision, 'mode': prepared.mode,
            'tips': [prepared.start_tip_index, prepared.tip_count],
            'initial_motion': getattr(prepared, 'initial_motion', None), 'final_motion': getattr(prepared, 'final_motion', None),
            'artifacts': [(a.name, a.sha256, sha256(a.content).hexdigest()) for a in prepared.artifacts]},
            sort_keys=True, allow_nan=False).encode()).hexdigest()

    def transfer_inputs(self, bindings):
        declarations, physical = [], []
        for b in bindings:
            value = {'container_id': b.reference.container_id, 'allocation_id': b.allocation_step_id,
                     'kind': 'well' if b.carrier_position is not None else 'tube', 'capacity_uL': b.capacity_uL}
            if b.carrier_position is not None:
                value['carrier'] = {'id': b.carrier_instance_id or b.carrier_id,
                                   'geometry': list(b.carrier_geometry), 'position': b.carrier_position}
            declarations.append(value)
            physical.append({'container_id': b.reference.container_id, 'allocation_id': b.allocation_step_id,
                             'labware': b.labware, 'position': self.device.native_position(b)})
        return declarations, physical

    def freeze_bindings(self, operations):
        # Semantic declarations appear progressively; their physical identities must remain stable.
        indexed_bindings = {}
        for op in operations:
            for binding in op.bindings:
                key = binding.reference.container_id
                if key in indexed_bindings and indexed_bindings[key] != binding:
                    raise MethodPreparationError('HAM_BATCH_BINDINGS_CHANGED', 'A container changed its frozen binding within the batch')
                indexed_bindings[key] = binding
        frozen_bindings = tuple(indexed_bindings.values())
        frozen_operations = []
        for op in operations:
            if is_dataclass(op):
                frozen_operations.append(replace(op, bindings=frozen_bindings))
            else:
                projected_op = copy(op)
                projected_op.bindings = frozen_bindings
                frozen_operations.append(projected_op)
        return tuple(frozen_operations)

    def prepare(self, step_id, operations):
        d = self.device
        if (d.configuration['mode'] not in ('simulation', 'physical') or not isinstance(operations, tuple) or not operations
                or not isinstance(step_id, str) or not step_id):
            raise MethodPreparationError('HAM_BATCH_INPUT_INVALID', 'Distinct ordered operations required')
        ids = tuple(o.intent.step_id for o in operations)
        if len(set(ids)) != len(ids) or step_id in ids:
            raise MethodPreparationError('HAM_BATCH_INPUT_INVALID', 'Distinct ordered operations required')
        cycle_bindings = {op.intent.step_id: op.bindings for op in operations
                          if getattr(op.intent, 'capability', None) == 'centrifuge'}
        operations = self.freeze_bindings(operations)
        self.require_station_methods(operations)
        initial = deepcopy(d.motion.state) if d.motion.settings is not None else None
        projected = copy(d.motion)
        projected.state = deepcopy(initial)
        if initial is not None:
            projected.require_known()
        kinds, transfers, modules = [], [], {}
        magnetic = d.magnetic.settings is not None and d.magnetic.settings['execution'] == 'venus_simulation' and any(getattr(op.intent, 'capability', None) == 'magnetic_separation' for op in operations)
        if magnetic:
            from culsma_driver_hamilton.instruments.magnet.method import HamiltonPassiveMagnetMethodInteractor
            magnetic_method = HamiltonPassiveMagnetMethodInteractor(d)
            magnetic_kinds, routed = magnetic_method.validate_operations(step_id, operations, allow_processing=True)
            modules['magnet'] = {**deepcopy(d.magnetic.settings), 'routed': {op.intent.step_id: route for op, route in zip(operations, routed)}}
        for op in operations:
            intent = op.intent
            if hasattr(intent, 'aliquots'):
                for b in op.bindings:
                    projected.require_location(b.labware)
                transfers.append(d.convert_intent(intent))
                kinds.append('transfer')
            elif hasattr(intent, 'destination'):
                converted = projected.convert(intent)
                projected.validate(converted)
                projected.state = {**projected.state, 'revision': projected.state['revision'] + 1,
                                   'location': converted.destination}
                kinds.append('labware_move')
            else:
                if magnetic and (getattr(intent, 'capability', None) == 'magnetic_separation' or hasattr(intent, 'producer_step_id')):
                    kinds.append('magnetic_release' if hasattr(intent, 'producer_step_id') else 'magnetic_separation')
                    continue
                targets = tuple(ResolvedContainerRef(t.container_id) for t in intent.targets)
                capability = getattr(intent, 'capability', None)
                if capability == 'centrifuge':
                    converted = HamiltonCentrifugeIntent(intent.step_id, targets, intent.drive_value,
                                                        intent.drive_unit, intent.duration_seconds)
                    module = d.centrifuge
                elif capability == 'orbital_shake':
                    converted = d.convert_shaking_intent(intent)
                    module = d.select_shaking_interactor(converted, op.bindings, getattr(op, 'description', {}).get('module_id'))
                elif capability == 'thermal_hold':
                    converted = d.convert_thermal_intent(intent)
                    module = d.select_thermal_interactor(converted, op.bindings, getattr(op, 'description', {}).get('module_id'))
                else:
                    raise MethodPreparationError('HAM_BATCH_OPERATION_UNSUPPORTED', 'Unsupported typed operation')
                validator = copy(module)
                validator.backend = HamiltonBatchPreparationInteractor()
                prepared = (validator.prepare(converted, cycle_bindings[intent.step_id], for_batch=True,
                                              rotor_loading=getattr(intent, 'rotor_loading', None))
                            if capability == 'centrifuge' else validator.prepare(converted, op.bindings))
                if initial is not None:
                    if capability != 'centrifuge':
                        raise MethodPreparationError('HAM_BATCH_MOTION_SCOPE_UNSUPPORTED', 'No commissioned exchange route')
                    projected.require_location(prepared.report['labware'], module=True)
                kind = 'cytomat' if module is d.incubation else 'hhs' if module in d.heater_shakers else 'centrifuge'
                kinds.append(kind)
                selected = modules.setdefault(kind, deepcopy(module.settings))
                if kind == 'centrifuge':
                    selected.setdefault('cycles', {})[intent.step_id] = prepared.report['rotor_loading']
                if kind == 'hhs':
                    selected.setdefault('step_settings', {})[intent.step_id] = deepcopy(module.settings)
                if kind == 'cytomat':
                    selected.setdefault('step_environments', {})[intent.step_id] = module.environment(converted)
                if kind in ('cytomat', 'hhs'):
                    selected.setdefault('step_labware', {})[intent.step_id] = prepared.report['labware']
        if initial is not None and projected.state['location'] != initial['location']:
            raise MethodPreparationError('HAM_BATCH_FINAL_PLACEMENT_UNSUPPORTED', 'This profile requires returning the plate to its initial endpoint')
        compilation = None
        clearances = {}
        tip_profiles = {}
        if transfers:
            d.require_tip_source()
            declarations, physical = self.transfer_inputs(operations[0].bindings)
            program = {'operation_order': tuple(op.intent.step_id for op in operations),
                       'transfers': [asdict(t) for t in transfers], 'containers': declarations,
                       'material_snapshots': [], 'well_positions': deepcopy(d.configuration.get('well_positions', {}))}
            if operations[0].description.get('channel_batches',{}).get('batches'):
                program['channel_batches']=operations[0].description['channel_batches']
            settings = deepcopy(d.configuration['execution'])
            settings['tips']['available_positions'] = d.remaining_tip_positions()
            if magnetic:
                tip_profiles = magnetic_method.transfer_profiles(settings, operations)
                clearances = magnetic_method.clearance_profiles(operations, routed, tip_profiles)
            from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import batch_selection
            aspiration = batch_selection(d.transfer_assessor, operations, routed if magnetic else (False,) * len(operations))
            compilation, layout, _ = d.preparer.compile(program, d.execution_layout(clearances), settings, physical,
                clearances=clearances, aspiration=aspiration,
                mounted_steps={op.intent.step_id for op, occupied in zip(operations, routed, strict=True) if occupied} if magnetic else set())
        else:
            layout = d.preparer.layout.execute(d.execution_layout(), d.configuration['execution']['waste'])
        if magnetic and not d.mounted:
            placement = d.magnetic.settings['placement']
            layout = magnetic_method.geometry.execute(d.configuration['layout'], d.configuration['execution']['waste'],
                next(magnetic_method.operation_plates(operations, magnetic_kinds)[op.intent.step_id]
                     for op, kind in zip(operations, magnetic_kinds) if kind == 'magnetic_separation'),
                placement['carrier'], placement['site'], placement.get('definition_reference'))
        from .simulation_clock_interactor import HamiltonSimulationClockInteractor
        simulation_clock = HamiltonSimulationClockInteractor(d.configuration)
        artifacts = self.emit(operations, kinds, modules, layout, compilation, simulation_clock)
        tip_count = compilation.final_planning_context.next_tip_index if compilation else 0
        constraints = [{'step_id':p.step_id, 'preferences':[asdict(r) for r in p.payload.constraint_resolutions]}
                       for p in compilation.plans if p.payload.constraint_resolutions] if compilation else []
        hhs_pool = isinstance(d.configuration.get('processing', {}).get('hhs'), list)
        parallel_waves = HamiltonHHSParallelInteractor().waves(operations, kinds, modules) if hhs_pool else ()
        processing_settings = [*modules.values(), *modules.get('hhs', {}).get('step_settings', {}).values()]
        from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
        channel_summary=HamiltonMultichannel().execution_summary(next(a.content.decode() for a in artifacts
            if a.name=='execution_batch_generated.hsl'), artifacts)
        report = {'channel_execution':channel_summary, 'constraint_resolutions':constraints, 'tip_load_id':d.tip_load_id, 'entrypoint': 'execution_batch_generated.hsl', 'operation_kind': 'execution_batch',
                  'member_step_ids': list(ids), 'operation_kinds': kinds, 'planned_tip_consumption': tip_count,
                  'physical_execution_supported': d.configuration['mode'] == 'physical', 'vendor_validation': 'not_performed',
                  'module_assignments': {step: settings['module_id'] for step, settings in modules.get('hhs', {}).get('step_settings', {}).items()},
                  'requests': [{'step_id': op.intent.step_id, 'kind': kind, 'intent': asdict(op.intent)}
                               for op, kind in zip(operations, kinds)],
                  'simulation_fidelity': 'vendor_control_flow_only' if d.configuration['mode'] == 'simulation' else None, 'physical_transport': d.configuration['mode'] == 'physical' and (any(k in ('labware_move', 'magnetic_separation') for k in kinds) or any(m.get('loading') == 'robot_transport_simulation' for m in processing_settings)),
                  'sample_temperature_measured': False, 'position_measured': False,
                  'execution': 'not_submitted', 'feedback_scope': 'batch',
                  'hhs_per_step_sessions': hhs_pool and any(k == 'hhs' and i not in {j for w in parallel_waves for j in w.indices} for i,k in enumerate(kinds)),
                  'hhs_parallel_waves': [[operations[i].intent.step_id for i in wave.indices] for wave in parallel_waves],
                  'shared_sessions': sorted({'hig' if k == 'centrifuge' else k for k in modules if not (hhs_pool and k == 'hhs' and not parallel_waves)}
                                            | ({'hig'} if 'labware_move' in kinds else set()))}
        if modules.get('cytomat', {}).get('loading') == 'robot_transport_simulation':
            report['transport_profile'] = modules['cytomat']['transport_profile']
            report['transport_simulated'] = d.configuration['mode'] == 'simulation'
        report['simulation_clock'] = simulation_clock.report()
        if compilation:
            report.update(d.preparer.tip_selection_report(compilation))
            if 'tip_methods' in d.configuration['execution']:
                report['tip_stock_fingerprint'] = d.tip_stock_fingerprint()
        if magnetic and d.mounted:
            report.update(magnet_model=d.mounted.support_model, mounted_placement=magnetic_method.placement_report(tip_profiles, clearances))
        if modules.get('centrifuge', {}).get('transport_profile') == 'native_instance_exchange_v1':
            s = modules['centrifuge']
            cycles = s['cycles']
            report['centrifuge_loading'] = {'cycles': cycles, 'return_to_source': True, 'mass_measured': False}
            first = next(iter(cycles.values()))
            if all(cycle == first for cycle in cycles.values()):
                report['centrifuge_loading'].update(first)
        prepared = PreparedHamiltonExecutionBatch(HamiltonExecutionBatchIntent(step_id, ids), artifacts, report,
            d.revision, d.configuration['mode'], d.tip_resource, tip_count, d.next_tip_index, initial, deepcopy(projected.state))
        d.backend.validate(prepared)  # Commission only the combined method, never its standalone components.
        self.preparations[id(prepared)] = (prepared, self.fingerprint(prepared))
        return prepared

    def describe(self, prepared):
        d = self.device
        saved = self.preparations.get(id(prepared))
        if (saved is None or saved[0] is not prepared or saved[1] != self.fingerprint(prepared)
                or prepared.configuration_revision != d.revision or prepared.start_tip_index != d.next_tip_index
                or prepared.report.get('tip_load_id','initial') != d.tip_load_id
                or ('tip_methods' in d.configuration['execution'] and prepared.tip_count
                    and prepared.report.get('tip_stock_fingerprint') != d.tip_stock_fingerprint())
                or (prepared.initial_motion is not None and prepared.initial_motion != d.motion.state)):
            raise MethodPreparationError('HAM_BATCH_PLAN_STALE', 'Prepared sequence, tips or placement changed')
        return {**deepcopy(prepared.report), 'step_id': prepared.intent.step_id,
                'resource_requirements': d.tip_requirements(prepared),
                'artifact_hashes': {a.name: a.sha256 for a in prepared.artifacts}, 'execution_status': 'prepared'}

    def execute(self, prepared, attempt_id):
        from ..device_models import HamiltonOperationOutcome
        d = self.device
        self.describe(prepared)
        del self.preparations[id(prepared)]
        if prepared.initial_motion is not None:
            d.motion.begin_batch(prepared.initial_motion)
        try:
            result = d.backend.execute(prepared, attempt_id)
        except Exception as error:
            result = HamiltonOperationOutcome('unknown', {'exception_type': type(error).__name__})
        count = result.consumed_tips
        outcome = result.outcome if result.outcome in ('completed', 'rejected', 'unknown') else 'unknown'
        if type(count) is not int or not 0 <= count <= prepared.tip_count:
            outcome, count = 'unknown', 0
        if outcome == 'completed' and count != prepared.tip_count or outcome == 'rejected' and count:
            outcome = 'unknown'
        consumed_resources = d.record_tip_consumption(prepared, outcome, count, result.evidence)
        if prepared.initial_motion is not None:
            d.motion.finish_batch(prepared.initial_motion, prepared.final_motion, outcome)
        from culsma_driver_hamilton.instruments.pipetting.monitoring import liquid_verification
        return {'outcome': outcome, 'mode': prepared.mode, 'step_id': prepared.intent.step_id,
                'configuration_revision': d.revision,
                'consumed_resources': consumed_resources,
                'payload': {'constraint_resolutions':deepcopy(prepared.report.get('constraint_resolutions', [])),
                            'operation_kind': 'execution_batch', 'member_step_ids': list(prepared.intent.member_step_ids),
                            'backend': deepcopy(result.evidence), 'liquid_verification':liquid_verification(result.evidence), 'feedback_scope': 'batch',
                            'requests': deepcopy(prepared.report['requests']),
                            **({'mounted_placement': deepcopy(prepared.report['mounted_placement'])}
                               if 'mounted_placement' in prepared.report else {})}}

    def transfer_fragment(self, fragment, entries, profile, *, cleanup=False):
        from culsma_driver_hamilton.instruments.pipetting.monitoring import HamiltonPipettingMonitoringEmitter
        monitoring = HamiltonPipettingMonitoringEmitter()
        serializer = self.device.preparer.compiler.emitter.serializer
        declarations, body = [], []
        for array in fragment.volume_arrays:
            bindings = [b for b in fragment.sequences if b.stroke_index == array.stroke_index]
            declarations += [f'sequence {b.symbol};' for b in bindings] + [f'variable {array.symbol}[];']
            for b in bindings:
                body += [f'{b.symbol}.Add({hsl_string(b.position.labware_id)},{hsl_string(b.position.position)});',
                         f'{b.symbol}.SetCurrentPosition(1);']
            body += [f'{array.symbol}.AddAsLast({hsl_number(v)});' for v in array.values_uL]
            for action in fragment.actions:
                if action.stroke_index == array.stroke_index:
                    if fragment.pipette_traverse:
                        body += fragment.pipette_traverse.approach(action.native_action, action.stroke_index, action.channel_index)
                    body += monitoring.before(action, profile)
                    body += [serializer.execute(action, tuple(entries[action.function_name]['parameters'])),
                             f'Trace({hsl_string("[CULSMA_BATCH] CALL_RETURNED " + action.stroke.action_id)});']
                    body += monitoring.after(action, profile, cleanup=cleanup)
                    if fragment.pipette_traverse:
                        mask = ''.join('1' if c == action.channel_index else '0' for c in range(1, 9))
                        body += fragment.pipette_traverse.depart(action.native_action, mask)
        return declarations, body

    def motion_fragment(self, intent, records):
        outbound = intent.destination.startswith('module:')
        names = (('SLOW_OUT_P', 'SLOW_OUT_Y', 'GET_E4', 'M5_APPROACH_CE_Y', 'M5_APPROACH_CE_POSITION',
                  'PUT_CE_BUCKET0', 'RESTORE_OUT_P', 'RESTORE_OUT_Y', 'PARK_AFTER_PUT_CE') if outbound else
                 ('SLOW_RETURN_P', 'SLOW_RETURN_Y', 'GET_CE_BUCKET0', 'M5_RETURN_CE_Y', 'M5_RETURN_CE_POSITION',
                  'PUT_E4', 'RESTORE_RETURN_P', 'RESTORE_RETURN_Y', 'PARK_FINAL'))
        source, target = (intent.labware, 'culsma_hig_bucket0') if outbound else ('culsma_hig_bucket0', intent.labware)
        first, last = ('A1', 'H12') if outbound else ('H12', 'A1')
        body = []
        if outbound:
            body += ['HomeEmpty();']
        body += ['Stopped(); HiGCheck("CLOSE_BEFORE_MOVE",HSLHiGCentrifugeLib::CloseShield());',
                 'HiGCheck("OPEN_BUCKET_0",HSLHiGCentrifugeLib::OpenShield(0));',
                 f'SetRoute({hsl_string(source)},{hsl_string(first)},{hsl_string(target)},{hsl_string(last)});',
                 f'OffsetDeck({hsl_string(intent.labware)},-5);']
        for name in names:
            record = records[name]
            if self.device.configuration['mode'] == 'simulation' and record['kind'] == 'FirmwareCommand':
                body += [f'Trace("[CULSMA_BATCH] {name} skipped_native_firmware_in_simulation=1");']
            else:
                body += [f'stepResults=ML_STAR._{record["command"]}("{record["guid"]}");']
        body += [f'OffsetDeck({hsl_string(intent.labware)},5);',
                 'Stopped(); HiGCheck("CLOSE_AFTER_MOVE",HSLHiGCentrifugeLib::CloseShield());']
        return body

    def stp(self, records):
        chosen = [r['record'] for r in records.values() if self.device.configuration['mode'] == 'physical' or r['kind'] != 'FirmwareCommand']
        body = ('HxCfgFile,3;\r\n\r\nConfigIsValid,Y;\r\n\r\n'+'\r\n\r\n'.join(chosen)).replace('\r\n','\n')
        content = ('\r\n'.join(body.splitlines())+'\r\n').encode()
        prefix = b'* $$author=Culsma$$valid=0$$time=2026-10-24 00:00$$checksum='
        footer = prefix + f'{zlib.crc32(content+prefix):08x}'.encode() + b'$$length=000$$'
        raw = content + footer.replace(b'length=000', f'length={len(footer)+2:03d}'.encode())
        return MethodArtifact('execution_batch_generated.stp', 'application/octet-stream', raw, sha256(raw).hexdigest())

    def emit(self, operations, kinds, modules, layout, compilation, simulation_clock):
        simulated = self.device.configuration['mode'] == 'simulation'
        execution = HamiltonExecutionContext(self.device.configuration['mode'])
        has_motion = 'labware_move' in kinds
        has_hig = has_motion or 'centrifuge' in kinds
        cy_exchange = modules.get('cytomat', {}).get('loading') == 'robot_transport_simulation'
        hig_exchange = modules.get('centrifuge', {}).get('transport_profile') == 'native_instance_exchange_v1'
        hhs_steps = modules.get('hhs', {}).get('step_settings', {})
        hhs_exchange = any(s.get('loading') == 'robot_transport_simulation' for s in hhs_steps.values()) if hhs_steps else modules.get('hhs', {}).get('loading') == 'robot_transport_simulation'
        hhs_pool = isinstance(self.device.configuration.get('processing', {}).get('hhs'), list)
        parallel = HamiltonHHSParallelInteractor()
        waves = parallel.waves(operations, kinds, modules) if hhs_pool else ()
        wave_starts = {w.indices[0]:w for w in waves}
        wave_members = {i for w in waves for i in w.indices}
        has_magnet = 'magnet' in modules
        magnet_method = None
        if has_magnet:
            from culsma_driver_hamilton.instruments.magnet.method import HamiltonPassiveMagnetMethodInteractor
            magnet_method = HamiltonPassiveMagnetMethodInteractor(self.device)
        mounted_magnet = bool(magnet_method and magnet_method.deck_transport)
        from culsma_driver_hamilton.instruments.plate_transport.deck_method import HamiltonDeckTransportMethodInteractor
        deck_transport = magnet_method.deck_transport if magnet_method else None
        if hhs_exchange and deck_transport is None:
            deck_transport = HamiltonDeckTransportMethodInteractor()
        deck_records = deck_transport.records() if deck_transport else {}
        library_transport = cy_exchange or hig_exchange or hhs_exchange or mounted_magnet
        if cy_exchange and has_motion:
            raise MethodPreparationError('HAM_CYTOMAT_EXCHANGE_BATCH_SCOPE_UNSUPPORTED',
                'The reviewed Cytomat route cannot yet share a method with another transport profile')
        artifacts = {a.name: a for a in layout.artifacts if a.name.endswith(('.lay', '.res'))}
        header = ['// VENUS method generated for ' + self.device.configuration['mode'] + ' execution.',
                  '#define INCLUDED_FROM_METHOD 1', 'global device ML_STAR ("layout_generated.lay","ML_STAR",hslTrue);',
                  'variable stepResults[];']
        fragments, entries, records = {}, {}, {}
        channel_skipped=set()
        if compilation:
            from culsma_driver_hamilton.instruments.pipetting.monitoring import HamiltonPipettingMonitoringEmitter
            monitoring = HamiltonPipettingMonitoringEmitter()
            if compilation.profile.monitoring.enabled:
                header += monitoring.headers()
            monitored_fragments = []
            from culsma_driver_hamilton.instruments.pipetting.catalog import method_includes, method_libraries
            directory, libraries, entries = method_libraries(compilation.artifacts)
            artifacts.update({a.name: a for a in libraries})
            header += method_includes(directory, (e['name'] for e in entries.values()
                if (compilation.profile.head96 or not e['function'].startswith('Head96'))
                and (e['function'] != 'MountedTraverse' or any(f.pipette_traverse for f in compilation.fragments))), compilation.profile.monitoring)
            for fragment in compilation.fragments:
                if has_magnet and modules['magnet']['routed'][fragment.plan.step_id]:
                    fragment = magnet_method.transfer_fragment(fragment,
                        magnet_method.operation_plates(operations, kinds)[fragment.plan.step_id])
                monitored_fragments.append(fragment)
                if not compilation.profile.channel_batches:
                    declarations, body = self.transfer_fragment(fragment, entries, compilation.profile, cleanup=True)
                    header += declarations
                    fragments[fragment.plan.step_id] = body
            contract = monitoring.contract(monitored_fragments, compilation.profile)
            if compilation.profile.channel_batches:
                from culsma_driver_hamilton.instruments.pipetting.channel_batch_emission import HamiltonChannelBatchEmission
                declarations,fragments,channel_skipped,contract=HamiltonChannelBatchEmission().render_transfer_groups(
                    monitored_fragments,compilation.profile,entries,self.device.preparer.compiler.emitter.serializer,
                    cleanup=True, placements=layout.placements)
                header+=declarations
            artifacts[contract.name] = contract
        elif library_transport:
            header += ['namespace CulsmaPipetting {', '}']
        if has_hig:
            header += ['#include "BioNex HiG\\\\HSLHiGCentrifugeLib.hsl"']
        if has_motion:
            header += ['#include "HSLDevLib.hsl"', 'sequence l_seqSource;', 'sequence l_seqTarget;', 'sequence deckPlate;',
                       'variable i_blnInverseGrip(hslTrue);',
                       HamiltonTransportMethodInteractor.long_grip_declaration(),
                       'variable i_intIPGLiftUpHeightCentrifuge(5),i_intIPGRetractDistanceCentrifuge(300);']
            records = {r['phase']: r for r in self.device.motion.emitter.profile()['records']}
        if 'cytomat' in kinds:
            header += ['#include "ThermoScientific Cytomat Interface\\\\ThermoScientific Cytomat Interface.hsl"']
        if hhs_exchange or mounted_magnet:
            header += deck_transport.declarations()
        if library_transport:
            header.insert(2, INCLUDE)
            if not records:
                initialize = next(row for row in HamiltonTransportMethodInteractor().profile()['records']
                                  if row['phase'] == 'INITIALIZE')
                records['INITIALIZE'] = initialize
        if has_magnet:
            magnet_records = magnet_method.records()
            records.update(magnet_records)
        records.update(deck_records)
        if cy_exchange and set(records) == {'INITIALIZE'}:
            hold = next(op.intent for op, kind in zip(operations, kinds) if kind == 'cytomat')
            files, _ = self.device.incubation.exchange_artifacts(
                self.device.convert_thermal_intent(hold), modules['cytomat']['step_labware'][hold.step_id])
            raw = files['cytomat_exchange_generated.stp']
            artifacts['execution_batch_generated.stp'] = MethodArtifact(
                'execution_batch_generated.stp', 'application/octet-stream', raw, sha256(raw).hexdigest())
        elif records:
            artifacts['execution_batch_generated.stp'] = self.stp(records)
        if library_transport:
            artifacts.update((a.name, a) for a in exchange_library(
                cytomat=cy_exchange, centrifuge=hig_exchange, simulated=simulated))
        if has_magnet and not mounted_magnet:
            header += ['sequence l_seqSource;', 'sequence l_seqTarget;',
                       HamiltonTransportMethodInteractor.long_grip_declaration()]
        header += ['namespace _Method {']
        if hhs_exchange or mounted_magnet:
            header += deck_transport.route_function()
        if 'cytomat' in kinds and self.device.configuration['mode'] == 'physical':
            header += HamiltonCytomatEnvironmentInteractor().source_lines()
        if 'hhs' in kinds:
            header += ['#include "HamiltonHeaterShaker3G\\\\HamiltonHeaterShaker3G.hsl"']
        if waves:
            header += parallel.declarations(waves) + parallel.cleanup_declarations()
        header += ['variable nativeError(0),batchHomed(hslFalse),cleanupDone(hslFalse),cleanupOk(hslFalse);',
                   'variable higOpen(hslFalse),hhsOpen(hslFalse),cytoOpen(hslFalse);',
                   'variable higResult(0),spinning(-2),spinError(""),firmware("");',
                   'variable hhsDevices[];', 'variable hhsSelected(-1),cytoId(-1),moduleResult(hslFalse);',
                   'variable tn(0.0),ta(0.0),hn(0.0),ha(0.0),cn(0.0),ca(0.0),o2n(0.0),o2a(0.0);',
                   'timer batchTimer;']
        if waves:
            header += parallel.cleanup_functions()
        header += ['function Cleanup() void {',
                   'if(cleanupDone==hslTrue) { return; } cleanupDone=hslTrue; cleanupOk=hslTrue; onerror goto CLEANUP_FAILED;']
        if waves:
            header += [parallel.cleanup_call()]
        if has_hig:
            header += ['if(higOpen==hslTrue) { higResult=HSLHiGCentrifugeLib::Disconnect(); if(higResult!=0) { cleanupOk=hslFalse; Trace("[CULSMA] BODY_ERROR hig_cleanup_unconfirmed"); } }']
        if 'hhs' in kinds and not waves:
            header += ['if(hhsOpen==hslTrue) { HamiltonHeaterShaker3G::Terminate(); }']
        if library_transport:
            header += ['TRANSPORTCONTROLLER::_ExitLibrary();']
        if 'cytomat' in kinds:
            header += ['if(cytoOpen==hslTrue) { moduleResult=ThermoScientific_Cytomat_Interface::Terminate(cytoId); if(moduleResult!=hslTrue) { cleanupOk=hslFalse; Trace("[CULSMA] BODY_ERROR cytomat_cleanup_unconfirmed"); } }']
        header += ['onerror goto 0; return;', 'CLEANUP_FAILED: {} onerror goto 0; cleanupOk=hslFalse;',
                   'Trace("[CULSMA] BODY_ERROR batch_cleanup_unconfirmed"); return; }',
                   'function Check(variable phase,variable code) void {',
                   'if(code!=hslTrue) { Trace("[CULSMA] BODY_ERROR phase=",phase); Cleanup(); abort; } }',
                   'function HiGCheck(variable phase,variable code) void {',
                   'if(code!=0) { Trace("[CULSMA] BODY_ERROR phase=",phase); Cleanup(); abort; } }']
        # Only emit symbols which are valid for the selected installed libraries.
        if has_hig:
            header += ['function Stopped() void { spinning=-2; HiGCheck("IS_SPINNING",HSLHiGCentrifugeLib::IsSpinning(spinning));',
                       'if(spinning!=0) { Trace("[CULSMA] BODY_ERROR ROTOR_NOT_STOPPED"); Cleanup(); abort; } }',
                       'function HomeEmpty() void { if(batchHomed==hslFalse) { Stopped();',
                       'HiGCheck("HOME_EMPTY",HSLHiGCentrifugeLib::Home()); batchHomed=hslTrue; } }']
        if has_motion:
            header += ['function SetRoute(string source,string sourcePosition,string target,string targetPosition) void {',
                       'sequence emptySequence; l_seqSource=emptySequence; l_seqTarget=emptySequence;',
                       'l_seqSource.Add(source,sourcePosition); l_seqTarget.Add(target,targetPosition);',
                       'l_seqSource.SetCurrentPosition(1); l_seqSource.SetMax(1);',
                       'l_seqTarget.SetCurrentPosition(1); l_seqTarget.SetMax(1); }',
                       'function OffsetDeck(string labware,variable delta) void { object deck; object plate; object edit;',
                       'deck=ML_STAR.GetDeckLayoutObject(); plate=deck.Labware(labware);',
                       'plate.GetObject2("{39A3639F-97AB-444D-86D3-253122BD2202}",edit);',
                       'if(edit.IsNull()) { Trace("[CULSMA] BODY_ERROR LAYOUT_UNRESOLVED"); Cleanup(); abort; } edit.MoveDelta(0,0,delta); }']
        if has_magnet and not mounted_magnet:
            header += ['function SetRoute(string source,string target) void {',
                'sequence emptySequence; l_seqSource=emptySequence; l_seqTarget=emptySequence;',
                'l_seqSource.Add(source,"A1"); l_seqTarget.Add(target,"A1");',
                'l_seqSource.SetCurrentPosition(1); l_seqSource.SetMax(1);',
                'l_seqTarget.SetCurrentPosition(1); l_seqTarget.SetMax(1); }']
        body = ['method main() void { onerror goto FAILED;',
                execution.guard('SIMULATION_REQUIRED'),
                f'Trace("[CULSMA_BATCH] MODE_GUARD venus_simulation={int(simulated)} hardware_simulation={int(simulated)}");']
        if library_transport:
            initialize = next(r for r in HamiltonTransportMethodInteractor().profile()['records'] if r['phase'] == 'INITIALIZE')
            body += ['TRANSPORTCONTROLLER::_InitLibrary();',
                     f'stepResults=ML_STAR._{initialize["command"]}("{initialize["guid"]}");']
        elif has_motion:
            for name in ('INITIALIZE', 'PARK_BEFORE_HIG_HOME'):
                r = records[name]
                body += [f'stepResults=ML_STAR._{r["command"]}("{r["guid"]}");']
        elif compilation:
            body += ['stepResults=CulsmaPipetting::Prep_Initialize_002(ML_STAR,0);']
        if has_hig:
            body += ['HiGCheck("WRAPPER_DISPATCH",HSLHiGCentrifugeLib::OverrideSimulation(hslFalse));',
                     f'HiGCheck("CONNECT",{execution.hig_connection(modules["centrifuge"]["adapter_id"])}); higOpen=hslTrue;', 'Stopped();']
        from culsma_driver_hamilton.instruments.heater_shaker.pool import HamiltonHHSPoolInteractor
        if 'hhs' in kinds and not hhs_pool:
            body += HamiltonHHSPoolInteractor().prelude(modules['hhs'], execution)
        if 'cytomat' in kinds:
            s = modules['cytomat']
            body += [f'Check("CYTOMAT_INITIALIZE",ThermoScientific_Cytomat_Interface::Initialize({execution.cytomat_port(s)},ThermoScientific_Cytomat_Interface::CytomatType::C5,{execution.hsl_simulation},cytoId)); cytoOpen=hslTrue;']
        step_functions = []
        function_index = 0
        for step_index, (op, kind) in enumerate(zip(operations, kinds)):
            if op.intent.step_id in channel_skipped:
                continue
            if step_index in wave_members:
                if step_index in wave_starts:
                    wave_body = parallel.emit(wave_starts[step_index], operations, modules['hhs'],
                        execution, simulation_clock, deck_transport, self.device.convert_shaking_intent)
                    name = f'ExecuteStep{function_index}'
                    function_index += 1
                    step_functions += [f'function {name}() void {{', *wave_body, '}']
                    body += [f'{name}();']
                continue
            intent = op.intent
            step_start = len(body)
            trace_step_id = execution_batch_trace_step_id(intent, kind)
            body += [f'Trace({hsl_string("[CULSMA_BATCH] STEP_BEGIN " + trace_step_id)});']
            if kind in ('centrifuge', 'hhs', 'cytomat'):
                module_key = 'hig' if kind == 'centrifuge' else kind
                plate = (modules[kind]['cycles'][intent.step_id]['buckets']['0'] if kind == 'centrifuge'
                         else modules[kind]['step_labware'][intent.step_id])
                body += [f'Trace("[CULSMA_LOAD] {module_key} plate=",{hsl_string(plate)});']
            if kind == 'transfer':
                body += fragments[intent.step_id]
            elif kind in ('magnetic_separation', 'magnetic_release'):
                home, dock = self.device.magnetic.operation_plate(intent, op.bindings), magnet_method.endpoint
                body += magnet_method.route(home if kind == 'magnetic_separation' else dock,
                                            dock if kind == 'magnetic_separation' else home, magnet_records)
                if kind == 'magnetic_separation':
                    body += [f'Check("MAGNET_TIMER",batchTimer.SetTimer({simulation_clock.seconds(intent.duration_seconds, intent.step_id)}));',
                             'Check("MAGNET_WAIT",batchTimer.WaitTimer(hslFalse));']
            elif kind == 'labware_move':
                body += self.motion_fragment(intent, records)
            elif kind == 'centrifuge':
                s = modules[kind]
                buckets = s['cycles'][intent.step_id]['buckets']
                if not has_motion:
                    body += ['HomeEmpty();']
                if hig_exchange:
                    if '1' in buckets:
                        from culsma_driver_hamilton.instruments.centrifuge.balance import HamiltonCentrifugeBalanceInteractor
                        body += HamiltonCentrifugeBalanceInteractor().load(buckets['1'], 1)
                    body += ['Stopped(); HiGCheck("OPEN_FOR_LOAD",HSLHiGCentrifugeLib::OpenShield(0));',
                        f'TRANSPORTCONTROLLER::IPG_DeckToCentrifuge(ML_STAR,{hsl_string(buckets["0"])});',
                        'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);']
                body += ['Stopped(); HiGCheck("CLOSE_FOR_SPIN",HSLHiGCentrifugeLib::CloseShield());',
                         f'HiGCheck("SPIN_AND_WAIT",HSLHiGCentrifugeLib::SpinAndWait({hsl_number(intent.drive_value)},{s["acceleration_percent"]},{s["deceleration_percent"]},{simulation_clock.seconds(intent.duration_seconds, intent.step_id)}));',
                         'Stopped(); HiGCheck("CHECK_SPIN_ERROR",HSLHiGCentrifugeLib::CheckSpinError(spinError));']
                if hig_exchange:
                    body += ['HiGCheck("OPEN_FOR_UNLOAD",HSLHiGCentrifugeLib::OpenShield(0));',
                        f'TRANSPORTCONTROLLER::IPG_CentrifugeToDeck(ML_STAR,{hsl_string(buckets["0"])});',
                        'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);',
                        'HiGCheck("CLOSE_AFTER_UNLOAD",HSLHiGCentrifugeLib::CloseShield());']
                    if '1' in buckets:
                        body += HamiltonCentrifugeBalanceInteractor().unload(buckets['1'], 1)
            elif kind == 'hhs':
                s = hhs_steps.get(intent.step_id, modules['hhs'])
                plate = modules['hhs']['step_labware'][intent.step_id]
                exchange = s['loading'] == 'robot_transport_simulation'
                if hhs_pool:
                    body += [f'Trace("[CULSMA_HHS] module=",{hsl_string(s["module_id"])});']
                    body += HamiltonHHSPoolInteractor().prelude(s, execution)
                    if waves:
                        body += ['hhsActiveIds.SetSize(0);', 'hhsActiveIds.AddAsLast(hhsSelected);']
                if exchange:
                    body += deck_transport.route(plate, s['transport_endpoint'])
                thermal = getattr(intent, 'capability', '') == 'thermal_hold'
                body += ['Check("STOP_SHAKER",HamiltonHeaterShaker3G::StopShaker(hhsSelected));',
                         'Check("STOP_HEAT",HamiltonHeaterShaker3G::StopTempCtrl(hhsSelected));',
                         'Check("LOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsSelected,hslTrue));']
                heating = thermal or self.device.convert_shaking_intent(intent).temperature_celsius is not None
                temperature = intent.temperature_celsius if thermal else self.device.convert_shaking_intent(intent).temperature_celsius
                if heating:
                    body += [f'Check("HEAT",HamiltonHeaterShaker3G::StartTempCtrl(hhsSelected,{hsl_number(temperature)},hslFalse));',
                             'Check("WAIT_TEMPERATURE",HamiltonHeaterShaker3G::WaitForTempCtrl(hhsSelected));']
                if not thermal:
                    body += [f'Check("SHAKE",HamiltonHeaterShaker3G::StartShaker(hhsSelected,{intent.rate_rpm}));']
                for segment in self.device.heater_shaker.emitter.timer_segments(intent.duration_seconds):
                    body += [f'Check("TIMER",batchTimer.SetTimer({simulation_clock.seconds(segment, intent.step_id)}));',
                             'Check("WAIT_TIMER",batchTimer.WaitTimer(hslFalse));']
                if not thermal:
                    body += ['Check("STOP",HamiltonHeaterShaker3G::StopShaker(hhsSelected));']
                if heating:
                    body += ['Check("STOP",HamiltonHeaterShaker3G::StopTempCtrl(hhsSelected));']
                body += ['Check("UNLOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsSelected,hslFalse));']
                if exchange:
                    body += deck_transport.route(s['transport_endpoint'], plate)
                if hhs_pool:
                    body += ['HamiltonHeaterShaker3G::Terminate(); hhsOpen=hslFalse;']
                    if waves:
                        body += ['hhsActiveIds.SetSize(0);']
            elif kind == 'cytomat':
                s = modules[kind]
                e = s['step_environments'][intent.step_id]
                if self.device.configuration['mode'] == 'physical':
                    call = HamiltonCytomatEnvironmentInteractor().call('cytoId', intent.temperature_celsius, e)
                else:
                    call = f'ThermoScientific_Cytomat_Interface::SetEnvironment(cytoId,{hsl_number(float(intent.temperature_celsius))},{hsl_number(float(e["humidity_percent"]))},{hsl_number(float(e["co2_percent"]))},{hsl_number(float(e["o2_percent"]))})'
                body += [f'Check("SET_ENVIRONMENT",{call});',
                         'Check("READ_ENVIRONMENT",ThermoScientific_Cytomat_Interface::GetEnvironment(cytoId,tn,ta,hn,ha,cn,ca,o2n,o2a));']
                if cy_exchange:
                    body += [f'TRANSPORTCONTROLLER::IPG_DeckToCytomat(ML_STAR,{hsl_string(s["step_labware"][intent.step_id])});']
                body += [f'Check("STORE",ThermoScientific_Cytomat_Interface::StorePlateByPosition(cytoId,{s["stacker"]},{s["level"]},hslTrue));']
                for segment in self.device.incubation.emitter.timer_segments(intent.duration_seconds):
                    body += [f'Check("TIMER",batchTimer.SetTimer({simulation_clock.seconds(segment, intent.step_id)}));',
                             'Check("WAIT_TIMER",batchTimer.WaitTimer(hslFalse));']
                body += [f'Check("RETRIEVE",ThermoScientific_Cytomat_Interface::GetPlateByPosition(cytoId,{s["stacker"]},{s["level"]},hslTrue));']
                if cy_exchange:
                    body += [f'TRANSPORTCONTROLLER::IPG_CytomatToDeck(ML_STAR,{hsl_string(s["step_labware"][intent.step_id])});',
                             'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);']
            body[step_start+1:step_start+1] = simulation_clock.traces(intent.step_id)
            body += [f'Trace({hsl_string("[CULSMA_BATCH] STEP_RETURNED " + trace_step_id)});']
            # A small number of logical operations can expand into thousands
            # of SDK statements. Bound the main statement list for every batch;
            # operation count is not a measure of VENUS interpreter stack use.
            name = f'ExecuteStep{function_index}'
            function_index += 1
            step_functions += [f'function {name}() void {{', *body[step_start:], '}']
            body[step_start:] = [f'{name}();']
        header += step_functions
        body += ['Cleanup(); if(cleanupOk!=hslTrue) { abort; }', 'Trace("[CULSMA] BODY_RETURNED;"); return;',
                 'FAILED: {} nativeError=err.GetId(); onerror goto 0;',
                 'Trace("[CULSMA] BODY_ERROR native_error=",nativeError); Cleanup(); abort;', '}', '}']
        artifact = make_hsl_artifact('execution_batch_generated.hsl', (sdk_notice() if records else []) + header + body, generation_time='2026-10-24 00:00')
        return (artifact, *artifacts.values())
