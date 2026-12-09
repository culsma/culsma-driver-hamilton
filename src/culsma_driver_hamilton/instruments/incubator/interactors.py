"""Prepare Cytomat incubation through the existing thermal-hold device contract."""
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
import re
from math import isfinite

from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.processing_models import HamiltonThermalHoldIntent, HamiltonEnvironmentCondition, PreparedHamiltonIncubation
from culsma_driver_hamilton.instruments.incubator.method import HamiltonCytomatMethodInteractor
from culsma_driver_hamilton.instruments.incubator.exchange import HamiltonCytomatExchangeMethodInteractor, EXCHANGE_LAYOUT_BODIES, INSTANCE_EXCHANGE_PROFILE
from culsma_driver_hamilton.interactors.layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor


class HamiltonIncubationConfigurationInteractor:
    def validate(self, configuration):
        processing = configuration.get('processing', {})
        if not isinstance(processing, dict):
            raise MethodPreparationError('HAM_PROCESSING_CONFIGURATION_INVALID', 'Processing configuration must be an object')
        if 'cytomat' not in processing:
            return None
        value = processing['cytomat']
        if isinstance(value, dict):
            value = HamiltonProcessingLabwareInteractor().resolve(configuration, value, 'HAM_CYTOMAT_PLATE_BINDING_REQUIRED')
        required = {'module_id', 'labware', 'stacker', 'level', 'environment', 'loading', 'end_environment'}
        native = isinstance(value, dict) and value.get('loading') == 'robot_transport_simulation'
        if native:
            required |= {'transport_profile'}
        if (not isinstance(value, dict) or not required <= set(value) or set(value) - required - {'simulation_com_port', 'com_port'}
                or value.get('loading') not in ('declared_simulation_exchange_fixture', 'robot_transport_simulation')
                or value.get('end_environment') != 'retain_requested'
                or not isinstance(value.get('module_id'), str)
                or re.fullmatch(r'[A-Za-z0-9_-]+', value['module_id']) is None):
            raise MethodPreparationError('HAM_CYTOMAT_SIMULATION_CONFIGURATION_REQUIRED', 'Explicit Cytomat simulation fixture required')
        if native and (value['transport_profile'] not in (*EXCHANGE_LAYOUT_BODIES, INSTANCE_EXCHANGE_PROFILE)
                       or configuration['layout'].get('schema') != 'hamilton_layout_instances_v1'):
            raise MethodPreparationError('HAM_CYTOMAT_EXCHANGE_PROFILE_UNSUPPORTED',
                'An imported instance layout and a supported Cytomat exchange profile are required')
        if native:
            # Migrate legacy scene snapshots to the existing per-instance route.
            value['transport_profile'] = INSTANCE_EXCHANGE_PROFILE
            from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
            rows = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
            if ('DWP96_CY' in configuration['execution']['capacities_uL']
                    or rows.get('DWP96_CY', {}).get('model') != 'ABg_96_VB_DWP_2200ul'
                    or rows.get('DWP96_CY', {}).get('native_angle_deg') != 0):
                raise MethodPreparationError('HAM_CYTOMAT_EXCHANGE_LAYOUT_UNSUPPORTED',
                    'The registered grip geometry and an empty exchange endpoint are required')
            value['labware'] = HamiltonProcessingLabwareInteractor().native_candidates(
                configuration, value['labware'], 'ABg_96_VB_DWP_2200ul', 0)
        plates = value.get('labware')
        if not isinstance(plates, list) or len(set(plates)) != len(plates):
            raise MethodPreparationError('HAM_CYTOMAT_PLATE_BINDING_REQUIRED', 'Distinct installed plates required')
        for plate in plates:
            HamiltonProcessingLabwareInteractor().require_plate(configuration, [plate],
                'HAM_CYTOMAT_PLATE_BINDING_REQUIRED')
        try:
            HamiltonCytomatMethodInteractor().validate_parameters(37, 2, value.get('com_port', value.get('simulation_com_port')),
                value['stacker'], value['level'], value['environment'])
        except ValueError as error:
            raise MethodPreparationError('HAM_CYTOMAT_CONFIGURATION_INVALID', str(error)) from error
        return deepcopy(value)

    def capabilities(self, configuration):
        settings = self.validate(configuration)
        if settings is None:
            return {}
        return {'thermal_hold': {settings['module_id']: {'labware': settings['labware'],
            'loading': settings['loading'], 'instrument_kind': 'incubator', 'temperature_range_celsius': [25, 50],
            # Each native exchange stores and retrieves one plate at the configured slot.
            'plates_per_round': 1,
            'maximum_hold_seconds': HamiltonCytomatMethodInteractor.maximum_hold_seconds,
            'environment_conditions': {name: {'unit':'%', 'minimum':0, 'maximum':100}
                                       for name in ('co2','o2','humidity')},
            'simulation_fidelity': 'vendor_control_flow_only'}}}


class HamiltonIncubationInteractor:
    def __init__(self, configuration, revision, backend, emitter=None, layout_exporter=None):
        self.configuration = deepcopy(configuration)
        self.settings = HamiltonIncubationConfigurationInteractor().validate(configuration)
        self.revision, self.backend = revision, backend
        self.emitter = emitter or HamiltonCytomatMethodInteractor()
        self.layout_exporter = layout_exporter

    def exchange_artifacts(self, intent, plate):
        if self.layout_exporter is None:
            raise MethodPreparationError('HAM_CYTOMAT_EXCHANGE_LAYOUT_REQUIRED', 'Native layout exporter required')
        snapshot = HamiltonLayoutSnapshotInteractor(self.layout_exporter.archive, self.layout_exporter.repository)
        content = snapshot.content(self.configuration['layout'])
        return HamiltonCytomatExchangeMethodInteractor().prepare(content, intent.temperature_celsius,
            intent.duration_seconds, self.environment(intent), self.settings['transport_profile'], plate, mode=self.configuration['mode'],
            port=HamiltonExecutionContext(self.configuration['mode']).cytomat_port(self.settings),
            stacker=self.settings['stacker'], level=self.settings['level'])

    def environment(self, intent):
        conditions = intent.environment_conditions
        if (not isinstance(conditions,tuple)
                or any(not isinstance(c,HamiltonEnvironmentCondition) for c in conditions)
                or len({c.name for c in conditions}) != len(conditions)):
            raise MethodPreparationError('HAM_CYTOMAT_ENVIRONMENT_INVALID','Distinct typed environment conditions required')
        effective = deepcopy(self.settings['environment'])
        for condition in conditions:
            if (condition.name not in ('co2','o2','humidity') or condition.unit != '%'
                    or type(condition.value) not in (int,float) or not isfinite(condition.value)
                    or not 0 <= condition.value <= 100):
                raise MethodPreparationError('HAM_CYTOMAT_ENVIRONMENT_UNSUPPORTED','Unsupported environment condition')
            effective[condition.name+'_percent'] = condition.value
        return effective

    def prepare(self, intent, bindings):
        if self.settings is None:
            raise MethodPreparationError('HAM_CYTOMAT_NOT_CONFIGURED', 'Cytomat is not configured')
        if not isinstance(intent, HamiltonThermalHoldIntent):
            raise MethodPreparationError('HAM_CYTOMAT_INTENT_INVALID', 'Typed thermal-hold intent required')
        s = self.settings
        environment = self.environment(intent)
        try:
            content = self.emitter.source(intent.temperature_celsius, intent.duration_seconds,
                HamiltonExecutionContext(self.configuration['mode']).cytomat_port(s), s['stacker'], s['level'], environment,
                mode=self.configuration['mode'])
        except ValueError as error:
            raise MethodPreparationError('HAM_CYTOMAT_PARAMETERS_UNSUPPORTED', str(error)) from error
        indexed = {b.reference.container_id: b for b in bindings}
        ids = {t.container_id for t in intent.targets}
        if len(indexed) != len(bindings) or not ids <= set(indexed):
            raise MethodPreparationError('HAM_CYTOMAT_TARGET_UNBOUND', 'Every target must be bound once')
        selected = {indexed[key].labware for key in ids}
        if len(selected) != 1 or not selected <= set(s['labware']):
            raise MethodPreparationError('HAM_CYTOMAT_PLATE_SCOPE_UNSUPPORTED', 'One configured plate per exposure required')
        plate = next(iter(selected))
        if ({indexed[key].labware for key in ids} != {plate}
                or any(b.labware == plate and key not in ids for key, b in indexed.items())
                or any(indexed[key].carrier_position is None for key in ids)):
            raise MethodPreparationError('HAM_CYTOMAT_PLATE_SCOPE_UNSUPPORTED', 'All bound wells on the fixture must share exposure')
        mapping = self.configuration.get('well_positions', {}).get(plate, {})
        if (any(indexed[key].well not in mapping for key in ids)
                or len({mapping[indexed[key].well] for key in ids}) != len(ids)):
            raise MethodPreparationError('HAM_CYTOMAT_WELL_MAP_REQUIRED', 'Distinct canonical wells require distinct native positions')
        report = {'entrypoint': 'cytomat_generated.hsl', 'operation_kind': 'thermal_hold',
            'device_module_kind': 'cytomat', 'module_id': s['module_id'], 'labware': plate,
            'loading': s['loading'], 'slot': {'stacker': s['stacker'], 'level': s['level']},
            'environment': {'temperature_celsius': intent.temperature_celsius, **environment},
            'end_environment': s['end_environment'], 'intent': asdict(intent),
            'simulation_fidelity': HamiltonExecutionContext(self.configuration['mode']).fidelity(), 'environment_readback': 'fixed_stub' if self.configuration['mode'] == 'simulation' else 'vendor',
            'temperature_stability_verified': False, 'sample_temperature_measured': False,
            'physical_transport': False, 'inventory_verified': False,
            'duration_clock': 'vendor_timer_after_store_acknowledgement',
            'timer_segments_seconds': list(self.emitter.timer_segments(intent.duration_seconds)),
            'planned_tip_consumption': 0, 'execution': 'not_submitted'}
        manifest = (json.dumps(report, sort_keys=True, separators=(',', ':'))+'\n').encode()
        artifacts = (MethodArtifact('cytomat_generated.hsl', 'text/x-hsl', content, sha256(content).hexdigest()),
            MethodArtifact('cytomat-method.json', 'application/json', manifest, sha256(manifest).hexdigest()))
        if s['loading'] == 'robot_transport_simulation':
            files, transport = self.exchange_artifacts(intent, plate)
            artifacts = tuple(MethodArtifact(name, 'application/octet-stream', raw, sha256(raw).hexdigest())
                              for name, raw in files.items())
            report.update(transport, entrypoint='cytomat_exchange_generated.hsl')
        prepared = PreparedHamiltonIncubation(intent, artifacts, report, self.revision, self.configuration['mode'])
        self.backend.validate(prepared)
        return prepared

    def describe(self, prepared):
        if (not isinstance(prepared, PreparedHamiltonIncubation)
                or prepared.configuration_revision != self.revision or prepared.mode != self.configuration['mode']):
            raise MethodPreparationError('HAM_CYTOMAT_PLAN_STALE', 'Incubation configuration changed')
        return {'step_id': prepared.intent.step_id, 'operation_kind': 'thermal_hold',
            'module_id': prepared.report['module_id'], 'loading': prepared.report['loading'],
            'simulation_fidelity': prepared.report['simulation_fidelity'],
            'request': asdict(prepared.intent), 'resource_requirements': {},
            'artifact_hashes': {a.name: a.sha256 for a in prepared.artifacts},
            'entrypoint': prepared.report['entrypoint'], 'execution_status': 'prepared'}
