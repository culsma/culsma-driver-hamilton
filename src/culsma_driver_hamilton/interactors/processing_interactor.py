"""Compose Hamilton processing capabilities without importing OS implementations."""
from .centrifuge_interactor import HamiltonCentrifugeConfigurationInteractor
from .heater_shaker_interactor import HamiltonHeaterShakerConfigurationInteractor
from .incubation_interactor import HamiltonIncubationConfigurationInteractor
from .cytomat_tube_interactor import HamiltonCytomatTubeConfigurationInteractor
from ..models import MethodPreparationError
from .magnetic_interactor import HamiltonMagneticConfigurationInteractor
from .tube_vortex_interactor import HamiltonTubeVortexConfigurationInteractor


class HamiltonProcessingConfigurationInteractor:
    modules = (
        ('centrifuge', 'centrifuge', ('centrifuge',), HamiltonCentrifugeConfigurationInteractor),
        ('hhs', 'shaker', ('thermal_hold', 'orbital_shake'), HamiltonHeaterShakerConfigurationInteractor),
        ('cytomat', 'incubator', ('thermal_hold',), HamiltonIncubationConfigurationInteractor),
        ('magnet', 'magnet', ('magnetic_separation',), HamiltonMagneticConfigurationInteractor),
        ('cytomat_tubes', 'incubator', ('thermal_hold',), HamiltonCytomatTubeConfigurationInteractor),
        ('hhs_vortex', 'vortexer', ('vortex',), HamiltonTubeVortexConfigurationInteractor),
    )

    def instrument_drivers(self, mode, *, local_vortex=False):
        if mode not in ('simulation', 'physical'):
            raise MethodPreparationError('HAM_MODE_INVALID', 'Explicit execution mode required')
        return {kind: operations for name, kind, operations, _ in self.modules}

    def validate(self, configuration):
        processing = configuration.get('processing', {})
        if not isinstance(processing, dict) or set(processing) - {name for name, _, _, _ in self.modules}:
            raise MethodPreparationError('HAM_PROCESSING_CONFIGURATION_INVALID', 'Unknown processing configuration')
        ids = []
        thermal_plates = []
        for name, _, _, validator in self.modules:
            settings = validator().validate(configuration)
            if settings is not None:
                ids.append(settings['module_id'])
                if name in {'hhs', 'cytomat'}:
                    thermal_plates.extend(settings['labware'])
        if len(set(ids)) != len(ids):
            raise MethodPreparationError('HAM_PROCESSING_MODULE_ID_DUPLICATE', 'Processing modules require distinct identities')
        if len(set(thermal_plates)) != len(thermal_plates):
            raise MethodPreparationError('HAM_THERMAL_MODULE_AMBIGUOUS', 'A plate requires one configured thermal route')

    def capabilities(self, configuration):
        self.validate(configuration)
        result = {}
        for _, _, _, validator in self.modules:
            for capability, modules in validator().capabilities(configuration).items():
                result.setdefault(capability, {}).update(modules)
        return result
