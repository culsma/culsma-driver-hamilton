"""Implement the existing operation-level device port; no OS runtime or scheduler."""
from copy import copy, deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
import json
from ..device_models import HamiltonOperationBackendPort, PreparedHamiltonTransfer, HamiltonTransferGroupIntent
from ..models import MethodArtifact, MethodPreparationError
from ..operations import ResolvedContainerRef, TransferAliquot, TransferIntent
from ..processing_models import (HamiltonCentrifugeIntent, PreparedHamiltonCentrifuge,
    HamiltonThermalHoldIntent, HamiltonEnvironmentCondition, HamiltonOrbitalShakeIntent, HamiltonVortexIntent,
    PreparedHamiltonHeaterShaker, PreparedHamiltonIncubation)
from culsma_driver_hamilton.instruments.centrifuge.interactors import HamiltonCentrifugeInteractor
from culsma_driver_hamilton.instruments.heater_shaker.interactors import HamiltonHeaterShakerInteractor
from culsma_driver_hamilton.instruments.heater_shaker.tube_vortex import HamiltonTubeVortexInteractor
from culsma_driver_hamilton.instruments.incubator.interactors import HamiltonIncubationInteractor
from culsma_driver_hamilton.instruments.incubator.tubes import ENTRYPOINT as CYTOMAT_TUBE_ENTRYPOINT, HamiltonCytomatTubeInteractor
from culsma_driver_hamilton.instruments.magnet.interactors import HamiltonMagneticInteractor
from ..processing_models import PreparedHamiltonMagnetic
from .processing_interactor import HamiltonProcessingConfigurationInteractor
from ..motion_models import PreparedHamiltonLabwareMove
from ..repositories.motion import MemoryHamiltonMotionStateRepository
from culsma_driver_hamilton.instruments.plate_transport.interactors import HamiltonMotionConfigurationInteractor, HamiltonLabwareMotionInteractor
from culsma_driver_hamilton.instruments.plate_transport.layout import HamiltonTransportLayoutInteractor
from .configuration_profile_interactor import HamiltonConfigurationProfileInteractor
from .device_layout_interactor import HamiltonDeviceLayoutInteractor
from .execution_batch_interactor import HamiltonExecutionBatchInteractor
from ..execution_batch_models import PreparedHamiltonExecutionBatch


class HamiltonDeviceExecutionInteractor:
    supports_collective_execution = True

    def observe_progress(self, observer):
        from contextlib import nullcontext
        observe = getattr(self.backend, 'observe_progress', None)
        return observe(observer) if callable(observe) else nullcontext()

    def __init__(self, preparer, configuration, backend: HamiltonOperationBackendPort, motion_repository=None, layout_profile=None):
        from .simulation_clock_interactor import HamiltonSimulationClockInteractor
        HamiltonSimulationClockInteractor(configuration)
        HamiltonProcessingConfigurationInteractor().validate(configuration)
        motion_settings = HamiltonMotionConfigurationInteractor().validate(configuration)
        if layout_profile is None or layout_profile.exporter is None:
            layout = getattr(preparer, 'layout', None)
            while isinstance(layout, HamiltonTransportLayoutInteractor):
                layout = layout.layout
            layout_profile = HamiltonConfigurationProfileInteractor(exporter=getattr(layout, 'layout', None),
                importer=getattr(layout_profile, 'importer', None))
        self.layout_profile = layout_profile
        preparer = copy(preparer)
        if motion_settings is not None:
            preparer.layout = HamiltonTransportLayoutInteractor(preparer.layout, motion_settings)
        self.preparer, self.backend = preparer, backend
        self.configuration = deepcopy(configuration)
        from .hardware_resolution_interactor import HamiltonHardwareResolutionInteractor
        self.hardware = HamiltonHardwareResolutionInteractor()
        self.mounted = self.hardware.resolve(self.configuration)
        if self.mounted:
            self.preparer.mounted_travel = self.hardware.mounted_travel(self.mounted, self.configuration)
        from culsma_driver_hamilton.instruments.pipetting.aspiration.preflight import HamiltonAspirationPreflightInteractor
        self.transfer_assessor = HamiltonAspirationPreflightInteractor(self.configuration, self.layout_profile)
        self.device_layout = HamiltonDeviceLayoutInteractor(self.layout_profile)
        self.execution_mode = configuration.get('execution_strategy', 'stepwise')
        if self.execution_mode not in ('stepwise', 'batch'):
            raise MethodPreparationError('HAM_EXECUTION_STRATEGY_INVALID', 'Use stepwise or batch')
        from culsma_driver_hamilton.instruments.pipetting.tips.state import HamiltonTipState
        self.tip_state = HamiltonTipState(configuration)
        self.transfer_preparations = {}
        from .device_setup_interactor import HamiltonDeviceSetupInteractor
        self.revision = HamiltonDeviceSetupInteractor.configuration_revision(configuration)
        self.centrifuge = HamiltonCentrifugeInteractor(configuration, self.revision, backend)
        from culsma_driver_hamilton.instruments.heater_shaker.pool import HamiltonHHSPoolInteractor
        pool = HamiltonHHSPoolInteractor()
        pool.settings(configuration)
        self.heater_shakers = tuple(HamiltonHeaterShakerInteractor(c, self.revision, backend,
            getattr(preparer, 'layout', None)) for c in pool.configurations(configuration))
        without_hhs = {**configuration, 'processing': {k:v for k,v in configuration.get('processing', {}).items() if k != 'hhs'}}
        self.heater_shaker = (self.heater_shakers[0] if self.heater_shakers else
            HamiltonHeaterShakerInteractor(without_hhs, self.revision, backend, getattr(preparer, 'layout', None)))
        self.vortexer = HamiltonTubeVortexInteractor(configuration, self.revision, backend)
        self.incubation = HamiltonIncubationInteractor(configuration, self.revision, backend,
            layout_exporter=getattr(preparer.layout, 'layout', None))
        self.cytomat_tubes = HamiltonCytomatTubeInteractor(configuration, self.revision, backend)
        self.magnetic = HamiltonMagneticInteractor(configuration,self.revision,backend)
        self.motion = HamiltonLabwareMotionInteractor(configuration, self.revision, backend,
            preparer.layout, motion_repository or MemoryHamiltonMotionStateRepository())
        self.execution_batches = HamiltonExecutionBatchInteractor(self)
        from ..action_receipts import ActionReceiptModules
        self.action_receipts = ActionReceiptModules.standard()

    def execution_layout(self, clearance_by_step=None):
        layout = self.configuration['layout']
        if self.mounted is None:
            return layout
        from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor
        exporter = self.preparer.layout.layout
        snapshot = HamiltonLayoutSnapshotInteractor(exporter.archive, exporter.repository)
        return self.hardware.mounted_layout(layout, self.mounted, snapshot, clearance_by_step)

    @property
    def simulation_scope(self):
        return getattr(self.backend, 'simulation_scope', 'station')

    def begin_simulation_run(self, run_id):
        self.backend.begin_simulation_run(run_id)
        self.tip_state.reset()
        self.transfer_preparations = {}

    def prepare_channel_batch(self, step_id, operations, channel_batches):
        from dataclasses import replace
        first=replace(operations[0],description={**operations[0].description,'channel_batches':channel_batches})
        return self.prepare_batch(step_id,(first,*operations[1:]))

    def prepare_batch(self, step_id, operations):
        if any(getattr(op, 'method', None) is not None for op in operations):
            raise MethodPreparationError('HAM_STEP_PROFILE_UNSUPPORTED', 'Step method bindings have been retired')
        if self.magnetic.settings is not None:
            prepared=self.magnetic.prepare_batch(self,step_id,operations)
            self.execution_batches.preparations[id(prepared)]=(prepared,self.execution_batches.fingerprint(prepared))
            return prepared
        return self.execution_batches.prepare(step_id, operations)

    def describe_batch(self, prepared):
        return self.execution_batches.describe(prepared)

    def prepare_labware_move(self, intent):
        return self.motion.prepare(intent)

    def describe_labware_move(self, prepared):
        return self.motion.describe(prepared)

    def describe_workspace(self):
        """Publish declared liquid positions and loading instructions, not sensed stock."""
        from .workspace_interactor import HamiltonWorkspaceInteractor
        configuration=deepcopy(self.configuration)
        configuration['execution'] = self.tip_state.preparation_settings()
        catalogue = HamiltonWorkspaceInteractor(configuration, self.layout_profile, self.transfer_assessor).describe()
        # Remaining stock changes after execution; the installed configuration does not.
        catalogue['configuration_revision'] = self.revision
        catalogue['pipetting_channels'] = self.describe_pipetting_channels()['available']
        return catalogue

    def carrier_geometries(self):
        return self.device_layout.geometries(self.configuration['layout'])

    def native_position(self, binding):
        mapping = self.configuration.get('well_positions', {}).get(binding.labware, {})
        if binding.carrier_position is not None or not binding.well.isdigit():
            if binding.well not in mapping:
                raise MethodPreparationError('HAM_DEVICE_WELL_MAP_REQUIRED', binding.well)
            return mapping[binding.well]
        return binding.well

    def convert_intent(self, intent):
        selection = getattr(intent, 'selection_kind', None)
        if selection not in (None, 'pipette_mix', 'centrifuge_supernatant'):
            raise MethodPreparationError('HAM_TRANSFER_SELECTION_UNSUPPORTED', 'No method for this fraction')
        return TransferIntent(intent.step_id, ResolvedContainerRef(intent.target.container_id),
            tuple(TransferAliquot(ResolvedContainerRef(a.source.container_id),a.volume_uL, tuple(getattr(a, "material_types", ()))) for a in intent.aliquots),
            intent.span, tuple(intent.requirements), tuple(intent.constraint_options), tuple(intent.environment_requirements),
            'pipette_mix' if selection == 'pipette_mix' else None)

    def convert_thermal_intent(self, intent):
        return HamiltonThermalHoldIntent(intent.step_id,
            tuple(ResolvedContainerRef(t.container_id) for t in intent.targets),
            intent.temperature_celsius, intent.duration_seconds,
            tuple(HamiltonEnvironmentCondition(c.name,c.value,c.unit)
                  for c in getattr(intent,'environment_conditions',())))

    def prepare_with_material(self, intent, bindings, expected_material):
        return self.prepare(intent, bindings, expected_material=expected_material)

    def describe_pipetting_channels(self):
        from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
        return HamiltonMultichannel().channels(self.configuration)

    def prepare_channel_transfer(self, intent, bindings, expected_material, channel_batches):
        if self.magnetic.settings is not None and self.magnetic.is_flowthrough(intent):
            prepared=self.magnetic.prepare_channel_group(self,intent.step_id,(intent,),bindings,expected_material,channel_batches)
            return replace(prepared,intent=self.convert_intent(intent))
        converted=self.convert_intent(intent)
        return self.prepare_method(converted,(converted,),bindings,expected_material=expected_material,channel_batches=channel_batches)

    def prepare_channel_group(self, group_id, intents, bindings, expected_material, channel_batches):
        if self.magnetic.settings is not None and any(self.magnetic.is_flowthrough(i) for i in intents):
            return self.magnetic.prepare_channel_group(self, group_id, intents, bindings, expected_material, channel_batches)
        members = tuple(self.convert_intent(intent) for intent in intents)
        group = HamiltonTransferGroupIntent(group_id, members)
        return self.prepare_method(group, members, bindings, expected_material=expected_material,
                                   channel_batches=channel_batches)

    def prepare_group_with_material(self, group_id, intents, bindings, expected_material):
        return self.prepare_group(group_id, intents, bindings, expected_material=expected_material)

    def prepare(self, intent, bindings, *, expected_material=()):
        if self.magnetic.settings is not None and self.magnetic.is_flowthrough(intent):
            return self.magnetic.prepare_transfer(self,intent,bindings,expected_material)
        converted = self.convert_intent(intent)
        return self.prepare_method(converted, (converted,), bindings, expected_material=expected_material)

    def prepare_group(self, group_id, intents, bindings, *, expected_material=()):
        if self.magnetic.settings is not None and any(self.magnetic.is_flowthrough(i) for i in intents):
            return self.magnetic.prepare_channel_group(self,group_id,intents,bindings,expected_material,None)
        members = tuple(self.convert_intent(intent) for intent in intents)
        group = HamiltonTransferGroupIntent(group_id, members)
        return self.prepare_method(group, members, bindings, expected_material=expected_material)

    def require_tip_source(self):
        if self.configuration['execution']['tips']['labware'] is None:
            raise MethodPreparationError('HAM_DEVICE_TIPS_UNCONFIGURED', 'Configure a tip source before liquid handling')
        if getattr(self.backend,'supports_tip_loads',False):
            from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
            if 'tip_methods' in self.configuration['execution']:
                for rack in HamiltonTipInventoryInteractor().resources(self.configuration['execution']):
                    if self.backend.tip_loads.snapshot(rack)['load_id'] != self.tip_load_ids.get(rack, 'initial'):
                        raise MethodPreparationError('HAM_TIP_LOAD_MISMATCH', f'Reconcile tip load {rack}')
                return
            if any(rack != self.tip_resource for rack, _ in HamiltonTipInventoryInteractor().addresses(self.configuration['execution']['tips'])):
                raise MethodPreparationError('HAM_TIP_POOL_REPLACEMENT_UNSUPPORTED', 'Multi-rack pools require run-scoped inventory')
            current=self.backend.tip_loads.snapshot(self.tip_resource)
            if current['load_id']!=self.tip_load_id:
                raise MethodPreparationError('HAM_TIP_LOAD_MISMATCH','Reconcile the tip-load record before preparing a method')

    def prepare_method(self, identity, intents, bindings, validate=True, *, expected_material=(), mounted=False, channel_batches=None):
        self.require_tip_source()
        declarations, physical = [], []
        for binding in bindings:
            declaration = {'container_id':binding.reference.container_id,'allocation_id':binding.allocation_step_id,
                           'kind':'well' if binding.carrier_position is not None else 'tube','capacity_uL':binding.capacity_uL}
            if binding.carrier_position is not None:
                declaration['carrier'] = {'id':binding.carrier_instance_id or binding.carrier_id,
                    'geometry':list(binding.carrier_geometry),'position':binding.carrier_position}
            declarations.append(declaration)
            physical.append({'container_id':binding.reference.container_id,'allocation_id':binding.allocation_step_id,
                             'labware':binding.labware,'position':self.native_position(binding)})
        program = {'transfers':[asdict(intent) for intent in intents],'containers':declarations,'material_snapshots':[],
                   'well_positions':deepcopy(self.configuration.get('well_positions', {}))}
        if channel_batches is not None:
            program['channel_batches'] = channel_batches
        execution = self.tip_state.preparation_settings()
        from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection, material_snapshot
        snapshots = {intents[0].step_id: material_snapshot(expected_material)} if expected_material else {}
        supports = {(intent.step_id, b.labware): self.transfer_assessor.support_for(b.labware, mounted)
                    for intent in intents for b in bindings}
        selection = StrokeSelection(self.transfer_assessor, snapshots, supports)
        result = self.preparer.prepare(program,self.execution_layout(),execution,physical, aspiration=selection,
            **({'mounted_steps': {i.step_id for i in intents}} if mounted and self.mounted else {}))
        result['report']['tip_load_id'] = self.tip_load_id
        if 'tip_methods' in execution:
            result['report']['tip_stock_fingerprint'] = self.tip_stock_fingerprint()
        result['report']['physical_execution_supported'] = self.configuration['mode'] == 'physical'
        artifacts = tuple(MethodArtifact(a['name'],'application/octet-stream',a['content'],a['sha256']) for a in result['artifacts'])
        prepared = PreparedHamiltonTransfer(identity,artifacts,result['report'],self.revision,self.configuration['mode'],
            self.tip_resource,result['report']['planned_tip_consumption'],self.next_tip_index)
        if validate:self.backend.validate(prepared)
        if 'tip_methods' in execution:
            self.transfer_preparations[id(prepared)] = (prepared, self.execution_batches.fingerprint(prepared))
        return prepared

    def describe_group(self, prepared):
        if not isinstance(prepared.intent,HamiltonTransferGroupIntent):
            raise MethodPreparationError('HAM_DEVICE_GROUP_REQUIRED','Expected a complete transfer group')
        return {**self.describe(prepared), 'collective':True,
                'member_step_ids':[m.step_id for m in prepared.intent.members],
                'member_descriptions':[{'step_id':m.step_id,'resource_requirements':{}}
                                       for m in prepared.intent.members]}

    def execute_group(self, prepared, attempt_id):
        self.describe_group(prepared)
        result = self.execute(prepared, attempt_id)
        result['payload']['member_step_ids'] = [m.step_id for m in prepared.intent.members]
        from culsma_driver_hamilton.instruments.pipetting.channel_receipts import HamiltonChannelReceipts
        result['payload']['member_outcomes'] = HamiltonChannelReceipts().member_outcomes(
            prepared, result['outcome'], result['payload']['backend'])
        return result

    def describe(self, prepared):
        if isinstance(prepared, PreparedHamiltonMagnetic):return self.magnetic.describe(prepared)
        if isinstance(prepared, PreparedHamiltonLabwareMove):
            return self.motion.describe(prepared)
        if isinstance(prepared, PreparedHamiltonCentrifuge):
            return self.centrifuge.describe(prepared)
        if isinstance(prepared, PreparedHamiltonHeaterShaker):
            return self.heater_shaker.describe(prepared)
        if isinstance(prepared, PreparedHamiltonIncubation):
            if prepared.report["entrypoint"] == CYTOMAT_TUBE_ENTRYPOINT:
                return self.cytomat_tubes.describe(prepared)
            return self.incubation.describe(prepared)
        if (prepared.configuration_revision != self.revision or prepared.start_tip_index != self.next_tip_index
                or prepared.report.get('tip_load_id','initial') != self.tip_load_id):
            raise MethodPreparationError('HAM_DEVICE_PLAN_STALE','Configuration or tip stock changed')
        if 'tip_methods' in self.configuration['execution']:
            saved = self.transfer_preparations.get(id(prepared))
            if (saved is None or saved[0] is not prepared or saved[1] != self.execution_batches.fingerprint(prepared)
                    or prepared.report.get('tip_stock_fingerprint') != self.tip_stock_fingerprint()):
                raise MethodPreparationError('HAM_DEVICE_PLAN_STALE', 'Prepared tip selection or stock changed')
        return {**({'channel_execution':deepcopy(prepared.report['channel_execution'])} if 'channel_execution' in prepared.report else {}),
                'step_id':prepared.intent.step_id,'constraint_resolutions':deepcopy(prepared.report.get('constraint_resolutions', [])),
                'warnings':deepcopy(prepared.report.get('warnings', [])),
                'resource_requirements':self.tip_requirements(prepared),
                'resource_positions':deepcopy(prepared.report.get('resource_positions', {})),
                'artifact_hashes':{a.name:a.sha256 for a in prepared.artifacts},
                'entrypoint':prepared.report['entrypoint'],'execution_status':'prepared'}

    def prepare_processing(self, intent, bindings):
        capability = getattr(intent, 'capability', None)
        if capability=='magnetic_separation' or (hasattr(intent,'producer_step_id') and hasattr(intent,'targets')):
            return self.magnetic.prepare(intent,bindings)
        if capability not in ('centrifuge', 'thermal_hold', 'orbital_shake', 'vortex'):
            raise MethodPreparationError('HAM_PROCESSING_UNSUPPORTED', 'Only configured Hamilton processing is supported')
        if capability == 'orbital_shake' and self.heater_shaker.settings is None:
            raise MethodPreparationError('HAM_HHS_NOT_CONFIGURED', 'HHS is not configured')
        if capability == 'thermal_hold' and self.heater_shaker.settings is None and self.incubation.settings is None and self.cytomat_tubes.settings is None:
            raise MethodPreparationError('HAM_THERMAL_MODULE_UNAVAILABLE', 'Thermal module is not configured')
        targets = tuple(ResolvedContainerRef(t.container_id) for t in intent.targets)
        if capability == 'thermal_hold':
            converted = self.convert_thermal_intent(intent)
            return self.prepare_selected_processing(self.select_thermal_interactor(converted, bindings), converted, intent, bindings)
        if capability == 'orbital_shake':
            converted = self.convert_shaking_intent(intent)
            return self.prepare_selected_processing(self.select_shaking_interactor(converted, bindings), converted, intent, bindings)
        if capability == 'vortex':
            if getattr(intent, 'environment_conditions', ()):
                raise MethodPreparationError('HAM_HHS_VORTEX_ENVIRONMENT_UNSUPPORTED', 'The local tube fixture supports unheated vortex only')
            converted = HamiltonVortexIntent(intent.step_id, targets, intent.rate_rpm, intent.duration_seconds)
            return self.vortexer.prepare(converted, bindings)
        converted = HamiltonCentrifugeIntent(intent.step_id, targets, intent.drive_value, intent.drive_unit, intent.duration_seconds)
        return self.prepare_selected_processing(self.centrifuge, converted, intent, bindings)

    def prepare_selected_processing(self, module, converted, intent, bindings):
        """Reuse the native method composer for local single-operation processing.

        The public operation keeps its identity and receipt contract. Only the
        HSL entrypoint changes to the independently decoded native batch form.
        Tube methods and robot Cytomat exchange methods have dedicated decoders.
        """
        native_module = (module in (*self.heater_shakers, self.centrifuge)
            or module is self.incubation and module.settings['loading'] == 'declared_simulation_exchange_fixture')
        if (not getattr(self.backend, 'processing_requires_native_batch', False) or not native_module):
            return module.prepare(converted, bindings)
        from copy import copy
        from dataclasses import replace
        from types import SimpleNamespace
        from .execution_batch_interactor import HamiltonBatchPreparationInteractor
        validator = copy(module)
        validator.backend = HamiltonBatchPreparationInteractor()
        original = validator.prepare(converted, bindings)
        operation = SimpleNamespace(intent=intent, bindings=bindings, description={"module_id": module.settings["module_id"]})
        native = self.execution_batches.prepare(intent.step_id + ':native', (operation,))
        self.execution_batches.preparations.pop(id(native), None)
        report = {**original.report, 'entrypoint': native.report['entrypoint'],
                  'native_method': native.report}
        prepared = replace(original, artifacts=native.artifacts, report=report)
        self.backend.validate(prepared)
        return prepared

    def convert_shaking_intent(self, intent):
        conditions = getattr(intent, 'environment_conditions', ())
        temperature = getattr(intent, 'temperature_celsius', None)
        if conditions:
            if (len(conditions) != 1 or conditions[0].name != 'thermal' or conditions[0].unit != 'C'
                    or temperature is not None):
                raise MethodPreparationError('HAM_HHS_ENVIRONMENT_UNSUPPORTED',
                    'HHS shaking supports temperature, not gas or humidity control')
            temperature = conditions[0].value
        return HamiltonOrbitalShakeIntent(intent.step_id,
            tuple(ResolvedContainerRef(t.container_id) for t in intent.targets),
            intent.rate_rpm, intent.duration_seconds, temperature)

    def select_shaking_interactor(self, intent, bindings, module_id=None):
        from culsma_driver_hamilton.instruments.heater_shaker.pool import HamiltonHHSPoolInteractor
        return HamiltonHHSPoolInteractor().select(self.heater_shakers, intent, bindings, module_id)

    def select_thermal_interactor(self, intent, bindings, module_id=None):
        ids = {target.container_id for target in intent.targets}
        indexed = {b.reference.container_id: b for b in bindings}
        if not ids <= set(indexed):
            raise MethodPreparationError('HAM_THERMAL_TARGET_UNBOUND', 'Thermal targets must be bound')
        plates = {indexed[key].labware for key in ids}
        candidates = [module for module in (*getattr(self, "heater_shakers", (self.heater_shaker,)), self.incubation)
                      if module.settings is not None and len(plates) == 1 and plates <= set(module.settings['labware'])]
        if self.cytomat_tubes.matches(plates):
            candidates.append(self.cytomat_tubes)
        if module_id is not None:
            candidates = [m for m in candidates if m.settings['module_id'] == module_id]
        if len(candidates) != 1:
            raise MethodPreparationError('HAM_THERMAL_MODULE_UNAVAILABLE', 'Exactly one thermal route must match the target plate')
        return candidates[0]

    def describe_processing(self, prepared):
        if isinstance(prepared, PreparedHamiltonMagnetic):return self.magnetic.describe(prepared)
        if isinstance(prepared, PreparedHamiltonIncubation):
            if prepared.report["entrypoint"] == CYTOMAT_TUBE_ENTRYPOINT:
                return self.cytomat_tubes.describe(prepared)
            return self.incubation.describe(prepared)
        if isinstance(prepared, PreparedHamiltonHeaterShaker):
            return self.heater_shaker.describe(prepared)
        return self.centrifuge.describe(prepared)

    def execute(self, prepared, attempt_id):
        result = self.execute_operation(prepared, attempt_id)
        return self.action_receipts.enrich(prepared, result)

    def execute_operation(self, prepared, attempt_id):
        if isinstance(prepared, PreparedHamiltonExecutionBatch):
            return self.execution_batches.execute(prepared, attempt_id)
        if isinstance(prepared, PreparedHamiltonLabwareMove):
            return self.motion.execute(prepared, attempt_id)
        self.describe(prepared)
        if self.motion.settings is not None:
            if isinstance(prepared, PreparedHamiltonCentrifuge):
                self.motion.require_location(prepared.report['labware'], module=True)
            elif isinstance(prepared, PreparedHamiltonTransfer):
                for binding in prepared.report['bindings']:
                    self.motion.require_location(binding['labware'])
            else:
                raise MethodPreparationError('HAM_MOTION_PROCESSING_ROUTE_UNSUPPORTED', 'Only the commissioned HiG route supports robot exchange')
        self.transfer_preparations.pop(id(prepared), None)
        result = self.backend.execute(prepared,attempt_id)
        count = result.consumed_tips
        if type(count) is not int or not 0 <= count <= prepared.tip_count:
            outcome, count = 'unknown', 0
        else:
            outcome = result.outcome if result.outcome in ('completed','rejected','unknown') else 'unknown'
        if outcome == 'completed' and count != prepared.tip_count:
            outcome = 'unknown'
        consumed_resources = self.record_tip_consumption(prepared, outcome, count, result.evidence)
        payload = {'attempt_id':attempt_id,'backend':deepcopy(result.evidence),
                   'consumable_positions':deepcopy(self.tip_state.last_pickup_positions),
                   'operation_kind': prepared.report.get('operation_kind', 'transfer')}
        if prepared.report.get('constraint_resolutions'):
            payload['constraint_resolutions'] = deepcopy(prepared.report['constraint_resolutions'])
        return {'outcome':outcome,'mode':prepared.mode,'step_id':prepared.intent.step_id,
                'configuration_revision':self.revision,
                'payload':payload,
                'consumed_resources':consumed_resources}

    def remaining_tip_positions(self):
        return self.tip_state.remaining_tip_positions()

    def tip_stock_fingerprint(self):
        return self.tip_state.tip_stock_fingerprint()

    def tip_requirements(self, prepared):
        return self.tip_state.tip_requirements(prepared)

    def record_tip_consumption(self, prepared, outcome, count, evidence):
        return self.tip_state.record_tip_consumption(prepared, outcome, count, evidence)

    def restore_labware_positions(self, revision, positions):
        return self.motion.restore_labware_positions(revision, positions)

    def restore_supply_loads(self, loads):
        self.tip_state.restore_supply_loads(loads)
        from .consumable_replacement_interactor import HamiltonConsumableReplacementInteractor
        HamiltonConsumableReplacementInteractor(self.configuration, self.backend).restore_operator_loads(loads)

    def restore_consumables(self, consumption):
        return self.tip_state.restore_consumables(consumption)

    def restore_consumable_positions(self, consumption, history):
        return self.tip_state.restore_consumable_positions(consumption, history)

    @property
    def next_tip_index(self):
        return self.tip_state.next_tip_index

    @next_tip_index.setter
    def next_tip_index(self, value):
        self.tip_state.next_tip_index = value

    @property
    def tip_load_id(self):
        return self.tip_state.tip_load_id

    @tip_load_id.setter
    def tip_load_id(self, value):
        self.tip_state.tip_load_id = value

    @property
    def tip_consumption(self):
        return self.tip_state.tip_consumption

    @tip_consumption.setter
    def tip_consumption(self, value):
        self.tip_state.tip_consumption = value

    @property
    def tip_load_ids(self):
        return self.tip_state.tip_load_ids

    @tip_load_ids.setter
    def tip_load_ids(self, value):
        self.tip_state.tip_load_ids = value

    @property
    def tip_positions(self):
        return self.tip_state.tip_positions

    @tip_positions.setter
    def tip_positions(self, value):
        self.tip_state.tip_positions = value

    @property
    def tip_resource(self):
        return self.tip_state.tip_resource

    @tip_resource.setter
    def tip_resource(self, value):
        self.tip_state.tip_resource = value

    def check_ready(self):
        self.backend.check_ready()

    def cancel_attempt(self, attempt_id, mode, description):
        cancel = getattr(self.backend, 'cancel_attempt', None)
        if not callable(cancel):
            raise ValueError('DEVICE_CANCELLATION_UNSUPPORTED')
        return cancel(attempt_id, mode, description)

    def close(self):
        self.backend.close()
