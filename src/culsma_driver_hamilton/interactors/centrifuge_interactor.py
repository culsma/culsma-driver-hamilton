"""Prepare HiG methods through the existing OS processing port."""
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
from math import isfinite
import re
from .processing_labware_interactor import HamiltonProcessingLabwareInteractor
from ..models import MethodArtifact, MethodPreparationError
from ..processing_models import HamiltonCentrifugeIntent, PreparedHamiltonCentrifuge
from .hig_method_interactor import HamiltonHiGMethodInteractor


class HamiltonCentrifugeConfigurationInteractor:
    def validate(self, configuration):
        processing = configuration.get('processing', {})
        if not isinstance(processing, dict):
            raise MethodPreparationError('HAM_PROCESSING_CONFIGURATION_INVALID', 'Processing configuration must be an object')
        if 'centrifuge' not in processing:
            return None
        value = processing.get('centrifuge')
        required = {'module_id', 'labware', 'adapter_id', 'acceleration_percent',
                    'deceleration_percent', 'loading'}
        if (not isinstance(value, dict)
                or not required <= set(value) or set(value) - required - {'method_profiles', 'transport_profile', 'balance_labware'}
                or value.get('loading') not in ('declared_simulation_fixture', 'robot_transport_simulation')
                or not isinstance(value.get('adapter_id'), str) or not value['adapter_id'].isdecimal()
                or not isinstance(value.get('module_id'), str)
                or re.fullmatch(r'[A-Za-z0-9_-]+', value['module_id']) is None):
            raise MethodPreparationError('HAM_HIG_SIMULATION_CONFIGURATION_REQUIRED', 'Explicit station module configuration required')
        if value.get('transport_profile') is not None:
            from .device_layout_interactor import HamiltonDeviceLayoutInteractor
            rows = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
            if (value['transport_profile'] != 'native_instance_exchange_v1'
                    or value['loading'] != 'robot_transport_simulation' or configuration.get('execution_strategy') != 'batch'
                    or configuration.get('motion') is not None
                    or configuration['layout']['schema'] != 'hamilton_layout_instances_v1'
                    or rows.get('DWP96_CE', {}).get('model') != 'ABg_96_VB_DWP_2200ul'
                    or rows.get('DWP96_CE', {}).get('native_angle_deg') != 180
                    or 'DWP96_CE' in configuration['execution']['capacities_uL']):
                raise MethodPreparationError('HAM_MOTION_HIG_BINDING_REQUIRED', 'A native batch and empty centrifuge endpoint required')
        elif value['loading'] == 'robot_transport_simulation' and configuration.get('motion') is None:
            raise MethodPreparationError('HAM_MOTION_HIG_BINDING_REQUIRED', 'Transported loading requires a motion profile')
        HamiltonProcessingLabwareInteractor().require_plate(configuration, value['labware'],
            'HAM_HIG_PLATE_BINDING_REQUIRED')
        from .centrifuge_balance_interactor import HamiltonCentrifugeBalanceInteractor
        HamiltonCentrifugeBalanceInteractor().validate(configuration, value)
        for key in ('acceleration_percent', 'deceleration_percent'):
            if type(value[key]) not in (int, float) or not isfinite(value[key]) or not 1 <= value[key] <= 100:
                raise MethodPreparationError('HAM_HIG_RAMP_INVALID', 'Ramp must be 1..100 percent')
        profiles = value.get('method_profiles', {})
        if not isinstance(profiles, dict) or set(profiles) - {'centrifuge_program'}:
            raise MethodPreparationError('HAM_HIG_PROFILE_INVALID', 'Unknown method profile')
        for profile in profiles.values():
            if (not isinstance(profile, dict) or set(profile) != {'profile_id', 'revision', 'duration_seconds'}
                    or any(not isinstance(profile[k], str) or not profile[k].strip() for k in ('profile_id', 'revision'))
                    or type(profile['duration_seconds']) not in (int, float)
                    or not isfinite(profile['duration_seconds'])
                    or not 0 < profile['duration_seconds'] <= HamiltonHiGMethodInteractor.maximum_hold_seconds):
                raise MethodPreparationError('HAM_HIG_PROFILE_INVALID', 'A bounded explicit method profile is required')
        return deepcopy(value)

    def capabilities(self, configuration):
        settings = self.validate(configuration)
        if settings is None:
            return {}
        return {'centrifuge': {settings['module_id']: {
            'labware': settings['labware'], 'method_profiles': settings.get('method_profiles', {}),
            'drive_ranges': {'g': list(HamiltonHiGMethodInteractor.drive_range_g)},
            'maximum_hold_seconds': HamiltonHiGMethodInteractor.maximum_hold_seconds,
            'loading': settings['loading']}}}


class HamiltonCentrifugeInteractor:
    def __init__(self, configuration, revision, backend, emitter=None):
        self.configuration = deepcopy(configuration)
        self.settings = HamiltonCentrifugeConfigurationInteractor().validate(configuration)
        self.revision, self.backend = revision, backend
        self.emitter = emitter or HamiltonHiGMethodInteractor()

    def prepare(self, intent, bindings, *, for_batch=False):
        if self.settings is None:
            raise MethodPreparationError('HAM_HIG_NOT_CONFIGURED', 'HiG is not configured')
        if self.settings.get('balance_labware') is not None:
            if not for_batch:
                raise MethodPreparationError('HAM_HIG_BALANCE_BATCH_REQUIRED', 'Counterbalance loading requires the complete batch')
            from .centrifuge_balance_interactor import HamiltonCentrifugeBalanceInteractor
            HamiltonCentrifugeBalanceInteractor().require_binding(self.settings, bindings)
        if (not isinstance(intent, HamiltonCentrifugeIntent) or not isinstance(intent.step_id, str)
                or not intent.step_id or not isinstance(intent.targets, tuple) or not intent.targets
                or len(set(intent.targets)) != len(intent.targets)):
            raise MethodPreparationError('HAM_HIG_INTENT_INVALID', 'Resolved unique targets required')
        minimum_g, maximum_g = HamiltonHiGMethodInteractor.drive_range_g
        if (intent.drive_unit != 'g' or type(intent.drive_value) not in (int, float)
                or not isfinite(intent.drive_value) or not minimum_g <= intent.drive_value <= maximum_g
                or type(intent.duration_seconds) not in (int, float)
                or not isfinite(intent.duration_seconds)
                or not 0 < intent.duration_seconds <= HamiltonHiGMethodInteractor.maximum_hold_seconds):
            raise MethodPreparationError('HAM_HIG_PARAMETERS_UNSUPPORTED', 'HiG requires 250..5000 g and 0..3600 seconds; RPM is not inferred')
        indexed = {b.reference.container_id: b for b in bindings}
        ids = {t.container_id for t in intent.targets}
        if len(indexed) != len(bindings) or not ids <= set(indexed):
            raise MethodPreparationError('HAM_HIG_TARGET_UNBOUND', 'Every resolved target must be bound')
        plate = self.settings['labware'][0]
        if ({indexed[key].labware for key in ids} != {plate}
                or any(b.labware == plate and key not in ids for key, b in indexed.items())
                or any(indexed[key].carrier_position is None for key in ids)):
            raise MethodPreparationError('HAM_HIG_PLATE_SCOPE_UNSUPPORTED', 'All bound wells on the declared plate must be exposed together')
        arguments = (intent.drive_value, intent.duration_seconds,
            self.settings['acceleration_percent'], self.settings['deceleration_percent'])
        content = (self.emitter.source(*arguments, transported=True, mode=self.configuration['mode'], adapter_id=self.settings['adapter_id'])
                   if self.settings['loading'] == 'robot_transport_simulation' else self.emitter.source(*arguments, mode=self.configuration['mode'], adapter_id=self.settings['adapter_id']))
        entrypoint = 'centrifuge_generated.hsl'
        report = {'entrypoint': entrypoint, 'operation_kind': 'centrifuge', 'module_id': self.settings['module_id'],
            'loading': self.settings['loading'], 'physical_transport': False,
            'intent': asdict(intent), 'labware': plate, 'execution': 'not_submitted',
            'planned_tip_consumption': 0}
        manifest = (json.dumps(report, sort_keys=True, separators=(',', ':'))+'\n').encode()
        artifacts = tuple(MethodArtifact(name, media, raw, sha256(raw).hexdigest()) for name, media, raw in (
            (entrypoint, 'text/x-hsl', content), ('centrifuge-method.json', 'application/json', manifest)))
        prepared = PreparedHamiltonCentrifuge(intent, artifacts, report, self.revision, self.configuration['mode'])
        self.backend.validate(prepared)
        return prepared

    def describe(self, prepared):
        if (not isinstance(prepared, PreparedHamiltonCentrifuge)
                or prepared.configuration_revision != self.revision or prepared.mode != self.configuration['mode']):
            raise MethodPreparationError('HAM_HIG_PLAN_STALE', 'Processing configuration changed')
        return {'step_id': prepared.intent.step_id, 'operation_kind': 'centrifuge',
            'module_id': prepared.report['module_id'], 'loading': prepared.report['loading'],
            'request': asdict(prepared.intent), 'resource_requirements': {},
            'artifact_hashes': {a.name: a.sha256 for a in prepared.artifacts},
            'entrypoint': prepared.report['entrypoint'], 'execution_status': 'prepared'}
