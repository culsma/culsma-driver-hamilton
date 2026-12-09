"""Prepare HHS operations using the selected backend."""
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
import re

from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.processing_models import HamiltonThermalHoldIntent, HamiltonOrbitalShakeIntent, PreparedHamiltonHeaterShaker
from culsma_driver_hamilton.instruments.heater_shaker.method import HamiltonHHSMethodInteractor


class HamiltonHeaterShakerConfigurationInteractor:
    def validate(self, configuration):
        processing = configuration.get('processing', {})
        if not isinstance(processing, dict):
            raise MethodPreparationError('HAM_PROCESSING_CONFIGURATION_INVALID', 'Processing configuration must be an object')
        if 'hhs' not in processing:
            return None
        value = processing['hhs']
        if isinstance(value, dict):
            value = HamiltonProcessingLabwareInteractor().resolve(configuration, value, 'HAM_HHS_PLATE_BINDING_REQUIRED')
        required = {'module_id', 'labware', 'connection_type', 'device_count', 'device_index', 'peripherybox_node', 'loading'}
        if isinstance(value, dict) and value.get('loading') == 'robot_transport_simulation':
            required |= {'transport_endpoint'}
        if (not isinstance(value, dict) or set(value) != required
                or value.get('loading') not in ('declared_simulation_fixture', 'robot_transport_simulation')
                or not isinstance(value.get('module_id'), str)
                or re.fullmatch(r'[A-Za-z0-9_-]+', value['module_id']) is None):
            raise MethodPreparationError('HAM_HHS_SIMULATION_CONFIGURATION_REQUIRED', 'Explicit HHS station configuration required')
        plates = value['labware']
        if (not isinstance(plates, list) or any(not isinstance(p, str) for p in plates)
                or len(set(plates)) != len(plates)):
            raise MethodPreparationError('HAM_HHS_PLATE_BINDING_REQUIRED', 'Distinct installed exchange plates required')
        for plate in plates:
            HamiltonProcessingLabwareInteractor().require_plate(configuration, [plate], 'HAM_HHS_PLATE_BINDING_REQUIRED')
        if value['loading'] == 'robot_transport_simulation':
            from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
            rows = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
            target = rows.get(value['transport_endpoint'], {})
            from culsma_driver_hamilton.instruments.plate_transport.deck_method import HamiltonDeckTransportMethodInteractor
            transport = HamiltonDeckTransportMethodInteractor()
            plates = HamiltonProcessingLabwareInteractor().native_candidates(configuration, plates,
                transport.handling['plate_model'], transport.handling['native_angle_deg'])
            value['labware'] = plates
            for plate in plates:
                transport.validate(rows[plate], target)
            if (configuration.get('execution_strategy') != 'batch' or configuration['layout']['schema'] != 'hamilton_layout_instances_v1'
                    or target.get('model') != 'ABg_96_VB_DWP_2200ul' or value['transport_endpoint'] in configuration['execution']['capacities_uL']
                    or target.get('native_angle_deg') != 0):
                raise MethodPreparationError('HAM_HHS_TRANSPORT_ENDPOINT_REQUIRED', 'An unloaded native ABgene HHS endpoint is required')
        try:
            HamiltonHHSMethodInteractor().validate_parameters('thermal_hold', 37, 2, value['connection_type'],
                value['device_count'], value['device_index'], value['peripherybox_node'])
        except ValueError as error:
            raise MethodPreparationError('HAM_HHS_CONFIGURATION_INVALID', str(error)) from error
        return deepcopy(value)

    def capabilities(self, configuration):
        from culsma_driver_hamilton.instruments.heater_shaker.pool import HamiltonHHSPoolInteractor
        result = {}
        for settings in HamiltonHHSPoolInteractor().settings(configuration):
            for operation, modules in self.module_capabilities(settings).items():
                result.setdefault(operation, {}).update(modules)
        return result

    def module_capabilities(self, settings):
        common = {'plates_per_round': 1,
                  'labware': settings['labware'], 'loading': settings['loading'],
                  'maximum_hold_seconds': HamiltonHHSMethodInteractor.maximum_hold_seconds,
                  'simulation_fidelity': 'vendor_control_flow_only'}
        return {'thermal_hold': {settings['module_id']: {**common, 'temperature_range_celsius': [25, 95]}},
                'orbital_shake': {settings['module_id']: {**common, 'rate_range_rpm': [100, 2500],
                    'default_motion': 'orbital',
                    'environment_conditions': {'thermal': {'unit': 'C', 'minimum': 25, 'maximum': 95}}}}}


class HamiltonHeaterShakerInteractor:
    def __init__(self, configuration, revision, backend, layout, emitter=None):
        self.configuration = deepcopy(configuration)
        self.settings = HamiltonHeaterShakerConfigurationInteractor().validate(configuration)
        self.revision, self.backend, self.layout = revision, backend, layout
        self.emitter = emitter or HamiltonHHSMethodInteractor()

    def prepare(self, intent, bindings):
        if getattr(intent,'environment_conditions',()):
            raise MethodPreparationError('HAM_HHS_ENVIRONMENT_UNSUPPORTED','HHS cannot control gas or humidity conditions')
        if self.settings is None:
            raise MethodPreparationError('HAM_HHS_NOT_CONFIGURED', 'HHS is not configured')
        if not isinstance(intent, (HamiltonThermalHoldIntent, HamiltonOrbitalShakeIntent)):
            raise MethodPreparationError('HAM_HHS_INTENT_INVALID', 'Typed HHS intent required')
        value = intent.temperature_celsius if isinstance(intent, HamiltonThermalHoldIntent) else intent.rate_rpm
        settings = self.settings
        try:
            content = self.emitter.source(intent.capability, value, intent.duration_seconds, settings['connection_type'],
                settings['device_count'], settings['device_index'], settings['peripherybox_node'],
                temperature_celsius=intent.temperature_celsius if isinstance(intent, HamiltonOrbitalShakeIntent) else None,
                mode=self.configuration['mode'])
        except ValueError as error:
            raise MethodPreparationError('HAM_HHS_PARAMETERS_UNSUPPORTED', str(error)) from error
        indexed = {b.reference.container_id: b for b in bindings}
        ids = {t.container_id for t in intent.targets}
        if len(indexed) != len(bindings) or not ids <= set(indexed):
            raise MethodPreparationError('HAM_HHS_TARGET_UNBOUND', 'Every resolved target must be bound once')
        plates = {indexed[key].labware for key in ids}
        if len(plates) != 1 or not plates <= set(settings['labware']):
            raise MethodPreparationError('HAM_HHS_PLATE_SCOPE_UNSUPPORTED', 'One configured plate is required per operation')
        plate, = plates
        if (any(b.labware == plate and key not in ids for key, b in indexed.items())
                or any(indexed[key].carrier_position is None for key in ids)):
            raise MethodPreparationError('HAM_HHS_PLATE_SCOPE_UNSUPPORTED', 'All bound wells on the declared plate must be exposed together')
        for key in ids:
            b = indexed[key]
            if b.well not in self.configuration.get('well_positions', {}).get(plate, {}):
                raise MethodPreparationError('HAM_HHS_WELL_MAP_REQUIRED', 'Canonical plate positions require a declared native map')
        mapping = self.configuration['well_positions'][plate]
        if len({mapping[indexed[key].well] for key in ids}) != len(ids):
            raise MethodPreparationError('HAM_HHS_WELL_MAP_REQUIRED', 'Distinct targets require distinct physical wells')
        if self.layout is None:
            raise MethodPreparationError('HAM_HHS_LAYOUT_REQUIRED', 'A driver layout exporter is required')
        exported = self.layout.execute(self.configuration['layout'], self.configuration['execution']['waste'])
        native = next(a for a in exported.artifacts if a.name == 'layout_generated.lay')
        report = {'entrypoint': 'hhs_generated.hsl', 'operation_kind': intent.capability,
            'module_id': settings['module_id'], 'labware': plate, 'loading': settings['loading'],
            'physical_transport': False, 'intent': asdict(intent), 'planned_tip_consumption': 0,
            'simulation_fidelity': HamiltonExecutionContext(self.configuration['mode']).fidelity(), 'sample_temperature_measured': False,
            'temperature_stability_measured': False, 'shaking_speed_measured': False,
            'duration_clock': 'vendor_timer', 'layout_sha256': native.sha256, 'execution': 'not_submitted'}
        manifest = (json.dumps(report, sort_keys=True, separators=(',', ':'))+'\n').encode()
        artifacts = (MethodArtifact('hhs_generated.hsl', 'text/x-hsl', content, sha256(content).hexdigest()), native,
            MethodArtifact('hhs-method.json', 'application/json', manifest, sha256(manifest).hexdigest()))
        prepared = PreparedHamiltonHeaterShaker(intent, artifacts, report, self.revision, self.configuration['mode'])
        self.backend.validate(prepared)
        return prepared

    def describe(self, prepared):
        if (not isinstance(prepared, PreparedHamiltonHeaterShaker)
                or prepared.configuration_revision != self.revision or prepared.mode != self.configuration['mode']):
            raise MethodPreparationError('HAM_HHS_PLAN_STALE', 'Processing configuration changed')
        return {'step_id': prepared.intent.step_id, 'operation_kind': prepared.intent.capability,
            'module_id': prepared.report['module_id'], 'loading': prepared.report['loading'],
            'simulation_fidelity': prepared.report['simulation_fidelity'],
            'request': asdict(prepared.intent), 'resource_requirements': {},
            'artifact_hashes': {a.name: a.sha256 for a in prepared.artifacts},
            'entrypoint': prepared.report['entrypoint'], 'execution_status': 'prepared'}
