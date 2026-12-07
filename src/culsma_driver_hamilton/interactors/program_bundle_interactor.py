"""Prepare one complete offline transfer method from OS-issued resolved identities."""
from hashlib import sha256
from copy import deepcopy
import json
from math import isfinite
from culsma.common.source import Span
from ..pipette_traverse import PipetteTraverse
from ..operations import ResolvedContainerRef, TransferAliquot, TransferIntent
from ..compilation_models import HamiltonHslProfile, HamiltonLayoutContract, HamiltonLayoutObject
from ..transfer_models import HamiltonContainerBinding, HamiltonDeviceContext, HamiltonLiquidPosition
from ..compilation_artifacts import build_compilation_manifest
from ..layout_models import HamiltonLayoutCatalogue
from ..models import MethodArtifact, MethodPreparationError
from ..pipetting_monitoring import PipettingMonitoring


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
        self.fields(execution, {'environment_id','channel','liquid_class','tips','waste','pipetting','capacities_uL'} | ({'liquid_methods'} & execution.keys()), 'HAM_BUNDLE_SETTINGS_INVALID')
        channel = self.fields(execution['channel'], {'id','index','min_volume_uL','max_volume_uL','volume_resolution_uL'} | ({'installed_indices','available_indices','head96'} & execution['channel'].keys()), 'HAM_BUNDLE_CHANNEL_INVALID')
        tips = self.fields(execution['tips'], {'labware','available_positions'}, 'HAM_BUNDLE_TIPS_INVALID')
        from .tip_inventory_interactor import HamiltonTipInventoryInteractor
        tip_addresses = HamiltonTipInventoryInteractor().addresses(tips)
        pipetting = self.fields(execution['pipetting'], {'aspiration_height_mm','dispense_height_mm','channel_use','dispense_mode'} | ({'monitoring','mix_with_dispense_tip'} & execution['pipetting'].keys()), 'HAM_BUNDLE_PIPETTING_INVALID')
        monitoring = PipettingMonitoring.parse(pipetting.get('monitoring'))
        required_positions = {(b['labware'], b['position']) for b in bindings if 'position' in b}
        required_positions.update(tip_addresses)
        candidate = self.layout.execute(configuration, execution['waste'], required_positions)
        resolved, binding_report = self.bind(program, candidate.placements, bindings, execution['capacities_uL'])
        positions = {p.name: p for p in candidate.placements if p.positions}
        tip = positions.get(tips['labware'])
        available = tips['available_positions']
        if tip is not None and tip.model in self.tip_models and isinstance(available, list) and not available:
            raise MethodPreparationError('HAM_TIPS_EXHAUSTED',
                'No available tip positions are declared for this run. Replenish or configure tips before starting.')
        if (tip is None or tip.model not in self.tip_models or not isinstance(available, list) or not available
                or any(rack not in positions or positions[rack].model != tip.model
                       or position not in positions[rack].positions for rack, position in tip_addresses)):
            raise MethodPreparationError('HAM_BUNDLE_TIPS_INVALID', 'Declare distinct available positions on an installed tip rack')
        artifacts = {a.name: a for a in candidate.artifacts}
        native = artifacts['layout_generated.lay']
        contract = HamiltonLayoutContract(native.sha256, tuple(HamiltonLayoutObject(p.name, p.positions, p.definition)
                                                             for p in candidate.placements if p.positions))
        maximum = min(self.positive(channel['max_volume_uL']), self.models[tip.model].tip_capacity_uL)
        context = HamiltonDeviceContext(execution['environment_id'], resolved, channel['id'], channel['min_volume_uL'],
            maximum, execution['liquid_class'], tips['labware'], len(available), 0, channel['volume_resolution_uL'])
        from dataclasses import replace
        from ..operations.pipetting.multichannel import HamiltonMultichannel
        capability=HamiltonMultichannel().channels({'execution':execution})
        default_channel=channel['index'] if channel['index'] in capability['available'] else capability['available'][0]
        profile = HamiltonHslProfile(context.environment_id, context.channel_id, default_channel, native,
            context.tip_resource_id, tuple(HamiltonLiquidPosition(rack, position) for rack, position in tip_addresses),
            self.layout.waste_position(candidate, execution['waste']),
            pipetting['aspiration_height_mm'], pipetting['dispense_height_mm'], pipetting['channel_use'],
            pipetting['dispense_mode'], (), contract, monitoring, pipetting.get('mix_with_dispense_tip', False))
        profile=replace(profile,available_channels=capability['available'])
        if program.get('channel_batches'):
            from dataclasses import replace
            from ..operations.pipetting.multichannel import HamiltonMultichannel
            capability = HamiltonMultichannel().channels({'execution': execution})
            batches = program['channel_batches']
            if batches.get('schema') != 'culsma_channel_batches_v1' or any(
                    m['channel'] not in capability['available'] for b in batches['batches'] for m in b):
                raise MethodPreparationError('HAM_CHANNEL_BATCH_INVALID', 'Unknown channel in OS plan')
            from ..operations.pipetting.head_selection import Head96Capability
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
        from ..operations.pipetting.liquid_methods import HamiltonLiquidMethods
        liquid_methods = HamiltonLiquidMethods(execution, {p.name: p.model for p in candidate.placements})
        result = self.compiler.compile(intents, context, profile, traverses or None, liquid_methods=liquid_methods,
                                       operation_order=program.get('operation_order'), **({'aspiration': aspiration} if aspiration is not None else {}))
        tip_model = (channel.get('head96') or {}).get('tip_models', {}).get(tip.model, {})
        supports = tip_model.get('prepared_tip_supports')
        if supports:
            planned = (tip_addresses[action.stroke.tip_index] for fragment in result.fragments
                       for action in fragment.actions if action.native_action == 'tip_pickup')
            HamiltonTipInventoryInteractor().validate_planned_pickups(planned, supports)
        return result, candidate, binding_report

    def prepare(self, program, configuration, execution, bindings, *, aspiration=None, mounted_steps=()):
        result, candidate, binding_report = self.compile(program, configuration, execution, bindings, aspiration=aspiration, mounted_steps=mounted_steps)
        manifest = build_compilation_manifest(result)
        output = {a.name: a for a in result.artifacts}
        output.update({a.name: a for a in candidate.artifacts if a.name != result.profile.layout.name})
        content = (json.dumps(manifest, indent=2) + '\n').encode()
        output['hamilton-method-manifest.json'] = MethodArtifact('hamilton-method-manifest.json', 'application/json', content, sha256(content).hexdigest())
        from ..operations.pipetting.multichannel import HamiltonMultichannel
        summary=HamiltonMultichannel().execution_summary(output[result.entrypoint].content.decode(), result.artifacts)
        return {'artifacts': tuple({'name': a.name, 'content': a.content, 'sha256': a.sha256} for a in output.values()),
            'report': {'status': 'prepared', 'entrypoint': result.entrypoint, 'layout_sha256': result.profile.layout.sha256,
                'constraint_resolutions': manifest['constraint_resolutions'], 'channel_execution': summary,
                'bindings': binding_report, 'planned_tip_consumption': result.final_planning_context.next_tip_index,
                'physical_execution_supported': False, 'vendor_validation': 'not_performed', 'execution': 'not_submitted',
                'settings_scope': 'Declared installed settings; waste origin, capacity, liquid class and calibration need onsite validation'}}
