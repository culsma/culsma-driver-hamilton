"""Map Vortexer requests to the local HHS tube fixture."""
from dataclasses import asdict
from hashlib import sha256
import json
from math import isfinite
import re

from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.processing_models import (
    HHS_VORTEX_ENTRYPOINT, HHS_VORTEX_MAXIMUM_SECONDS, HHS_VORTEX_RATE_RANGE_RPM,
    HHS_VORTEX_SCHEMA, PreparedHamiltonHeaterShaker,
)
from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor


class HamiltonTubeVortexConfigurationInteractor:
    def validate(self, configuration):
        settings = configuration.get('processing', {}).get('hhs_vortex')
        if settings is None:
            return None
        if isinstance(settings, dict):
            settings = HamiltonProcessingLabwareInteractor().resolve(
                configuration, settings, 'HAM_HHS_VORTEX_POSITIONS_INVALID', tubes=True)
        if (configuration.get('execution_strategy', 'stepwise') != 'stepwise'
                or not isinstance(settings, dict)
                or set(settings) != {'module_id', 'labware', 'positions', 'default_rate_rpm'}
                or not isinstance(settings['module_id'], str)
                or not re.fullmatch(r'[A-Za-z0-9_-]+', settings['module_id'])
                or type(settings['default_rate_rpm']) is not int
                or not HHS_VORTEX_RATE_RANGE_RPM[0] <= settings['default_rate_rpm'] <= HHS_VORTEX_RATE_RANGE_RPM[1]):
            raise MethodPreparationError('HAM_HHS_VORTEX_FIXTURE_INVALID', 'Local stepwise HHS tube fixture with an explicit default rate required')
        owner = HamiltonProcessingLabwareInteractor()
        from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
        for model_id in owner.compatible_models(configuration, configuration['processing']['hhs_vortex'],
                'HAM_HHS_VORTEX_POSITIONS_INVALID', tubes=True):
            model = HamiltonDeviceLayoutInteractor.models[model_id]
            owner.require_model_positions(model, settings['positions'], 'HAM_HHS_VORTEX_POSITIONS_INVALID')
            if model.model_id != 'SMP_CAR_32_EPIL_A01_2.0mLTubes.rck':
                raise MethodPreparationError('HAM_HHS_VORTEX_RACK_UNSUPPORTED', 'A supported microtube geometry is required')
        for labware in settings['labware']:
            model = HamiltonProcessingLabwareInteractor().require_tube_positions(
                configuration, labware, settings['positions'], 'HAM_HHS_VORTEX_POSITIONS_INVALID')
        return settings

    def capabilities(self, configuration):
        settings = self.validate(configuration)
        if settings is None:
            return {}
        return {'vortex': {settings['module_id']: {
            'instrument_kind': 'vortexer', 'labware': settings['labware'],
            'holders_per_round': 1, 'exposure_groups': {name: [[well] for well in settings['positions']] for name in settings['labware']},
            'rate_range_rpm': list(HHS_VORTEX_RATE_RANGE_RPM), 'default_rate_rpm': settings['default_rate_rpm'],
            'maximum_hold_seconds': HHS_VORTEX_MAXIMUM_SECONDS, 'simulation_fidelity': 'local_model_only',
        }}}


class HamiltonTubeVortexInteractor:
    def __init__(self, configuration, revision, backend):
        self.settings = HamiltonTubeVortexConfigurationInteractor().validate(configuration)
        self.revision = revision
        self.backend = backend

    def prepare(self, intent, bindings):
        if self.settings is not None and not getattr(self.backend, 'supports_local_hhs_vortex', False):
            raise MethodPreparationError('HAM_HHS_VORTEX_LOCAL_ONLY', 'The HHS tube fixture requires the local run simulator')

        if self.settings is None:
            raise MethodPreparationError('HAM_HHS_VORTEX_NOT_CONFIGURED', 'No HHS tube fixture is configured')
        targets = {target.container_id for target in intent.targets}
        matches = [binding for binding in bindings if binding.reference.container_id in targets]
        if (len(intent.targets) != 1 or len(matches) != 1
                or matches[0].labware not in self.settings['labware']
                or matches[0].well not in self.settings['positions']
                or any(b.labware == matches[0].labware and b.well == matches[0].well and b is not matches[0]
                       for b in bindings)):
            raise MethodPreparationError('HAM_HHS_VORTEX_SCOPE_UNSUPPORTED', 'One tube in the declared HHS fixture is required')
        if (type(intent.rate_rpm) is not int
                or not HHS_VORTEX_RATE_RANGE_RPM[0] <= intent.rate_rpm <= HHS_VORTEX_RATE_RANGE_RPM[1]
                or type(intent.duration_seconds) not in (int, float) or not isfinite(intent.duration_seconds)
                or not 0 < intent.duration_seconds <= HHS_VORTEX_MAXIMUM_SECONDS):
            raise MethodPreparationError('HAM_HHS_VORTEX_PARAMETERS_UNSUPPORTED', 'The rate or duration exceeds the local fixture limits')
        binding = matches[0]
        request = {'schema': HHS_VORTEX_SCHEMA, 'labware': binding.labware, 'well': binding.well,
                   'rate_rpm': intent.rate_rpm, 'seconds': intent.duration_seconds}
        content = json.dumps(request, sort_keys=True, allow_nan=False).encode()
        artifact = MethodArtifact(HHS_VORTEX_ENTRYPOINT, 'application/json', content, sha256(content).hexdigest())
        report = {'entrypoint': HHS_VORTEX_ENTRYPOINT, 'operation_kind': intent.capability, 'module_id': self.settings['module_id'],
                  'labware': binding.labware, 'loading': 'declared_simulation_fixture', 'intent': asdict(intent),
                  'simulation_fidelity': 'local_model_only', 'vendor_validation': 'not_performed',
                  'physical_transport': False, 'mixing_verified': False, 'request': request}
        prepared = PreparedHamiltonHeaterShaker(intent, (artifact,), report, self.revision, 'simulation')
        self.backend.validate(prepared)
        return prepared
