"""Prepare one complete offline transfer method from OS-issued resolved identities."""
from .tips.models import TipDisposal, TipSelection
from culsma_driver_hamilton.diagnostics.definitions import HamiltonDiagnosticCode
from culsma_driver_hamilton.diagnostics.reporting import HamiltonDiagnostics
from culsma_driver_hamilton.instruments.pipetting.tips.selection import TipSelector
from dataclasses import replace
from hashlib import sha256
from copy import deepcopy
import json
from math import isfinite
from culsma.common.source import Span
from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse
from culsma_driver_hamilton.operations import ResolvedContainerRef, TransferAliquot, TransferIntent
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonHslProfile, HamiltonLayoutContract, HamiltonLayoutObject
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonContainerBinding, HamiltonDeviceContext, HamiltonLiquidPosition
from culsma_driver_hamilton.instruments.pipetting.compilation_artifacts import build_compilation_manifest
from culsma_driver_hamilton.layout_models import HamiltonLayoutCatalogue
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.monitoring import PipettingMonitoring


class HamiltonProgramBundleInteractor:
    models = {m.model_id: m for m in HamiltonLayoutCatalogue.models}
    shared_vessels = {'RGT_200ml_A00', 'RGT_CONT_60ML_BC_A00'}
    tip_models = {m.model_id for m in HamiltonLayoutCatalogue.models if m.tip_capacity_uL is not None}

    def __init__(self, layout, compiler):
        self.layout, self.compiler = layout, compiler
        self.mounted_travel = None

    def fields(self, value, expected, code):
        if not isinstance(value, dict) or set(value) != set(expected):
            raise MethodPreparationError(code, 'Required fields: ' + ', '.join(sorted(expected)))
        return value

    def positive(self, value):
        if type(value) not in {int, float} or not isfinite(value) or value <= 0:
            raise MethodPreparationError('HAM_BUNDLE_CAPACITY_INVALID', 'Finite positive declared capacity required')
        return float(value)

    def bind(self, program, placements, bindings, capacities):
        by_name = {p.name: p for p in placements if p.positions}
        declarations = {item['container_id']: item for item in program['containers']}
        if len(declarations) != len(program['containers']) or len(bindings) != len(declarations):
            raise MethodPreparationError('HAM_BUNDLE_BINDING_COVERAGE', 'Exactly one binding per resolved container required')
        resolved, report, used, seen = [], [], set(), set()
        if not isinstance(capacities, dict):
            raise MethodPreparationError('HAM_BUNDLE_CAPACITY_INVALID', 'Declare capacities by physical labware ID')
        for binding in bindings:
            identity, name = binding['container_id'], binding['labware']
            if identity not in declarations or identity in seen or name not in by_name:
                raise MethodPreparationError('HAM_BUNDLE_BINDING_INVALID', 'Unknown or duplicate resolved binding')
            seen.add(identity)
            declaration, place = declarations[identity], by_name[name]
            if binding.get('allocation_id') != declaration['allocation_id']:
                raise MethodPreparationError('HAM_BUNDLE_BINDING_INVALID', 'Binding allocation differs from resolved declaration')
            if declaration.get('carrier') is not None:
                geometry = self.models.get(place.model)
                if geometry is None or tuple(declaration['carrier']['geometry']) != geometry.geometry:
                    raise MethodPreparationError('HAM_BUNDLE_PLATE_GEOMETRY_INVALID', name)
                mapping = program.get('well_positions', {}).get(name, {})
                logical = declaration['carrier']['position']
                if not isinstance(mapping, dict) or logical not in mapping:
                    raise MethodPreparationError('HAM_BUNDLE_WELL_MAP_REQUIRED', logical)
            if place.model not in self.models or place.model in self.tip_models or place.system_owned:
                raise MethodPreparationError('HAM_BUNDLE_LIQUID_LOCATION_INVALID', 'Liquid binding requires a supported non-tip, non-waste model')
            shared = place.model in self.shared_vessels
            position = binding.get('position')
            if position is None and shared:
                position = place.positions[0]
            if position not in place.positions:
                raise MethodPreparationError('HAM_BUNDLE_POSITION_REQUIRED', 'Explicit well position required for multi-container labware')
            liquid_key = (name, 'shared_vessel' if shared else position)
            if liquid_key in used:
                raise MethodPreparationError('HAM_BUNDLE_PHYSICAL_CONTAINER_ALIAS', 'One physical liquid container cannot represent two semantic containers')
            used.add(liquid_key)
            if name not in capacities:
                raise MethodPreparationError('HAM_BUNDLE_CAPACITY_MISSING', name)
            capacity = self.positive(capacities[name])
            if self.positive(declaration['capacity_uL']) > capacity:
                raise MethodPreparationError('HAM_BUNDLE_CAPACITY_MISMATCH', name)
            for snapshot in program['material_snapshots']:
                if identity in snapshot:
                    volume = snapshot[identity]
                    if type(volume) not in {int, float} or not isfinite(volume) or not 0 <= volume <= capacity:
                        raise MethodPreparationError('HAM_BUNDLE_MATERIAL_VOLUME_INVALID', identity)
            resolved.append(HamiltonContainerBinding(ResolvedContainerRef(identity), HamiltonLiquidPosition(name, position)))
            report.append({**binding, 'position': position, 'physical_container': list(liquid_key),
                           'capacity_uL': capacity, 'position_selection': 'automatic' if 'position' not in binding else 'explicit'})
        return tuple(resolved), report

    def compile(self, program, configuration, execution, bindings, *, clearances=None, aspiration=None, mounted_steps=()):
        from .tips.inventory import HamiltonTipInventoryInteractor
        execution = HamiltonTipInventoryInteractor().preparation_settings(execution)
        self.fields(execution, {'environment_id','channel','liquid_class','tips','waste','pipetting','capacities_uL'} | ({'liquid_methods','tip_methods'} & execution.keys()), 'HAM_BUNDLE_SETTINGS_INVALID')
        channel = self.fields(execution['channel'], {'id','index','min_volume_uL','max_volume_uL','volume_resolution_uL'} | ({'model','installed_indices','available_indices','head96'} & execution['channel'].keys()), 'HAM_BUNDLE_CHANNEL_INVALID')
        tips = self.fields(execution['tips'], {'labware','available_positions'}, 'HAM_BUNDLE_TIPS_INVALID')
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        tip_addresses = HamiltonTipInventoryInteractor().addresses(tips)
        pipetting = self.fields(execution['pipetting'], {'aspiration_height_mm','dispense_height_mm','channel_use','dispense_mode'} | ({'monitoring','mix_with_dispense_tip','emptying_methods','tip_disposal'} & execution['pipetting'].keys()), 'HAM_BUNDLE_PIPETTING_INVALID')
        monitoring = PipettingMonitoring.parse(pipetting.get('monitoring'))
        required_positions = {(b['labware'], b['position']) for b in bindings if 'position' in b}
        required_positions.update(tip_addresses)
        candidate = self.layout.execute(configuration, execution['waste'], required_positions)
        resolved, binding_report = self.bind(program, candidate.placements, bindings, execution['capacities_uL'])
        positions = {p.name: p for p in candidate.placements if p.positions}
        tip = positions.get(tips['labware'])
        available = tips['available_positions']
        if tip is not None and tip.model in self.tip_models and isinstance(available, list) and not available:
            raise HamiltonDiagnostics.preparation_error(HamiltonDiagnosticCode.STOCK_EMPTY,
                'No available tip positions are declared for this run. Replenish or configure tips before starting.', {'available': 0})
        if (tip is None or tip.model not in self.tip_models or not isinstance(available, list) or not available
                or any(rack not in positions or positions[rack].model not in self.tip_models
                       or position not in positions[rack].positions for rack, position in tip_addresses)):
            raise MethodPreparationError('HAM_BUNDLE_TIPS_INVALID', 'Declare distinct available positions on an installed tip rack')
        artifacts = {a.name: a for a in candidate.artifacts}
        native = artifacts['layout_generated.lay']
        contract = HamiltonLayoutContract(native.sha256, tuple(HamiltonLayoutObject(p.name, p.positions, p.definition)
                                                             for p in candidate.placements if p.positions))
        from culsma_driver_hamilton.instruments.pipetting.configuration import planning_context
        context = planning_context(execution,
            {name: {'model': place.model} for name, place in positions.items()}, self.models, resolved)
        from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
        capability=HamiltonMultichannel().channels({'execution':execution})
        default_channel=channel['index'] if channel['index'] in capability['available'] else capability['available'][0]
        profile = HamiltonHslProfile(context.environment_id, context.channel_id, default_channel, native,
            context.tip_resource_id, tuple(HamiltonLiquidPosition(rack, position) for rack, position in tip_addresses),
            self.layout.waste_position(candidate, execution['waste']),
            pipetting['aspiration_height_mm'], pipetting['dispense_height_mm'], pipetting['channel_use'],
            pipetting['dispense_mode'], (), contract, monitoring, pipetting.get('mix_with_dispense_tip', False))
        profile = replace(profile, available_channels=capability['available'],
                          tip_disposal=pipetting.get('tip_disposal', TipDisposal.DISCARD))
        if profile.tip_disposal is TipDisposal.RETURN_TO_ORIGIN:
            profile = replace(profile, monitoring=replace(monitoring, native_results=True))
        if program.get('channel_batches'):
            from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
            capability = HamiltonMultichannel().channels({'execution': execution})
            batches = program['channel_batches']
            if batches.get('schema') != 'culsma_channel_batches_v1' or any(
                    m['channel'] not in capability['available'] for b in batches['batches'] for m in b):
                raise MethodPreparationError('HAM_CHANNEL_BATCH_INVALID', 'Unknown channel in OS plan')
            from culsma_driver_hamilton.instruments.pipetting.head_selection import Head96Capability
            head96 = Head96Capability.from_station(channel.get('head96'), execution, candidate.placements,
                                                   batches.get('independent_steps', ()))
            profile = replace(profile, head96=head96, channel_batches=tuple(batches['batches']),
                              position_coordinates=HamiltonMultichannel().coordinates(candidate.placements),
                              shared_liquid_labwares=tuple(p.name for p in candidate.placements if p.model in self.shared_vessels))
        intents = tuple(TransferIntent(t['step_id'], ResolvedContainerRef(t['target']['container_id']),
            tuple(TransferAliquot(ResolvedContainerRef(a['source']['container_id']), a['volume_uL'], tuple(a.get('material_types', ()))) for a in t['aliquots']),
            Span(**t['span']) if t['span'] is not None else None, tuple(t['requirements']),
            tuple(t['constraint_options']), tuple(t['environment_requirements']),
            t.get('self_transfer_policy')) for t in program['transfers'])
        traverses = {step: PipetteTraverse.from_json(selection['pipette_traverse'])
                     for step, selection in (clearances or {}).items() if 'pipette_traverse' in selection}
        if self.mounted_travel:
            traverses = self.mounted_travel.step_heights((intent.step_id for intent in intents), mounted_steps, traverses)
        from culsma_driver_hamilton.instruments.pipetting.liquid_methods import HamiltonLiquidMethods
        liquid_methods = HamiltonLiquidMethods(execution, {p.name: p.model for p in candidate.placements})
        result = self.compiler.compile(intents, context, profile, traverses or None, liquid_methods=liquid_methods,
                                       operation_order=program.get('operation_order'), **({'aspiration': aspiration} if aspiration is not None else {}))
        for model in {positions[rack].model for rack, _ in tip_addresses}:
            tip_model = (channel.get('head96') or {}).get('tip_models', {}).get(model, {})
            supports = tip_model.get('prepared_tip_supports')
            if supports:
                planned = (tip_addresses[action.stroke.tip_index] for fragment in result.fragments
                           for action in fragment.actions if action.native_action == 'tip_pickup'
                           and positions[tip_addresses[action.stroke.tip_index][0]].model == model)
                HamiltonTipInventoryInteractor().validate_planned_pickups(planned, supports)
        return result, candidate, binding_report

    def prepare(self, program, configuration, execution, bindings, *, aspiration=None, mounted_steps=()):
        result, candidate, binding_report = self.compile(program, configuration, execution, bindings, aspiration=aspiration, mounted_steps=mounted_steps)
        output, constraints, summary = self.transfer_artifacts(result, candidate)
        return {'artifacts': tuple({'name': a.name, 'content': a.content, 'sha256': a.sha256} for a in output.values()),
            'report': {'status': 'prepared', 'entrypoint': result.entrypoint, 'layout_sha256': result.profile.layout.sha256,
                'constraint_resolutions': constraints, 'channel_execution': summary,
                **result.report_values(),
                'bindings': binding_report, 'planned_tip_consumption': result.final_planning_context.next_tip_index,
                **self.tip_selection_report(result),
                'physical_execution_supported': False, 'vendor_validation': 'not_performed', 'execution': 'not_submitted',
                'settings_scope': 'Declared installed settings; waste origin, capacity, liquid class and calibration need onsite validation'}}

    def transfer_artifacts(self, result, candidate):
        manifest = build_compilation_manifest(result)
        output = {a.name: a for a in result.artifacts}
        output.update({a.name: a for a in candidate.artifacts if a.name != result.profile.layout.name})
        content = (json.dumps(manifest, indent=2) + '\n').encode()
        output['hamilton-method-manifest.json'] = MethodArtifact('hamilton-method-manifest.json', 'application/json', content, sha256(content).hexdigest())
        from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
        summary=HamiltonMultichannel().execution_summary(output[result.entrypoint].content.decode(), result.artifacts)
        return output, manifest['constraint_resolutions'], summary

    def tip_selection_report(self, result):
        from dataclasses import asdict
        context = result.final_planning_context
        warnings = [warning for plan in result.plans
                    for warning in TipSelector().warnings(plan.payload.planning_context, plan.payload.strokes)]
        # One owner per fresh pickup, in the same order as resource_positions.
        # A reused tip remains attributed to the step that picked it up.
        owners, selections, resources = {}, [], {}
        for plan in result.plans:
            for stroke in plan.payload.strokes:
                position = result.profile.tip_positions[stroke.tip_index]
                if stroke.pickup:
                    owners.setdefault(position.labware_id, []).append(plan.step_id)
                if not context.tip_capabilities and result.profile.tip_disposal is TipDisposal.DISCARD:
                    continue
                selection = TipSelection(plan.step_id, stroke.action_id, position.labware_id,
                                         position.position, stroke.pickup, stroke.eject)
                if not context.tip_capabilities:
                    if selection.rack != result.profile.tip_resource_id:
                        raise MethodPreparationError('HAM_TIP_POLICY_UNSUPPORTED', 'Multiple racks require rack-specific inventory')
                    selections.append(asdict(selection))
                    if selection.pickup:
                        resources[selection.rack] = resources.get(selection.rack, 0) + 1
                    continue
                tip = context.tip_capabilities[stroke.tip_index]
                selections.append(dict(**asdict(selection),
                    aliquot_index=stroke.aliquot_index, volume_uL=stroke.volume_uL, model=tip.model,
                    liquid_class=stroke.liquid_class,
                    volume_range=dict(minimum_uL=tip.minimum_uL, maximum_uL=tip.maximum_uL,
                                      minimum_policy='warning',
                                      capacity_uL=tip.capacity_uL,
                                      evidence=[asdict(item) for item in tip.range_evidence])))
                if stroke.pickup:
                    resources[tip.resource_id] = resources.get(tip.resource_id, 0) + 1
        disposal = result.profile.tip_disposal.value
        if not context.tip_capabilities and not selections:
            return {'warnings': warnings, 'resource_step_ids': owners, 'tip_disposal': disposal}
        from .tips.inventory import HamiltonTipInventoryInteractor
        return {'tip_disposal': disposal, 'tip_selections': selections, 'tip_resource_requirements': resources, 'resource_step_ids': owners,
                'resource_positions': HamiltonTipInventoryInteractor().pickup_positions(selections), 'warnings': warnings}
