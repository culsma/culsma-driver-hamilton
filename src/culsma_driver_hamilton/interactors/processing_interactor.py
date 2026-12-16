"""Compose Hamilton processing capabilities without importing OS implementations."""
from culsma_driver_hamilton.instruments.centrifuge.interactors import HamiltonCentrifugeConfigurationInteractor
from culsma_driver_hamilton.instruments.heater_shaker.interactors import HamiltonHeaterShakerConfigurationInteractor
from culsma_driver_hamilton.instruments.incubator.interactors import HamiltonIncubationConfigurationInteractor
from culsma_driver_hamilton.instruments.incubator.tubes import HamiltonCytomatTubeConfigurationInteractor
from ..models import MethodPreparationError
from culsma_driver_hamilton.instruments.magnet.interactors import HamiltonMagneticConfigurationInteractor
from culsma_driver_hamilton.instruments.heater_shaker.tube_vortex import HamiltonTubeVortexConfigurationInteractor


class HamiltonProcessingConfigurationInteractor:
    modules = (
        ('centrifuge', 'centrifuge', ('centrifuge',), HamiltonCentrifugeConfigurationInteractor),
        ('hhs', 'shaker', ('thermal_hold', 'orbital_shake'), HamiltonHeaterShakerConfigurationInteractor),
        ('cytomat', 'incubator', ('thermal_hold',), HamiltonIncubationConfigurationInteractor),
        ('magnet', 'magnet', ('magnetic_separation',), HamiltonMagneticConfigurationInteractor),
        ('cytomat_tubes', 'incubator', ('thermal_hold',), HamiltonCytomatTubeConfigurationInteractor),
        ('hhs_vortex', 'vortexer', ('vortex',), HamiltonTubeVortexConfigurationInteractor),
    )

    @staticmethod
    def can_compose_method(configuration):
        """Tube fixtures need individual calls. Local magnet methods only contain transfers and magnet commands."""
        processing = configuration.get('processing', {})
        if not isinstance(processing, dict):
            raise MethodPreparationError('HAM_PROCESSING_CONFIGURATION_INVALID', 'Expected processing modules')
        if processing.keys() & {'cytomat_tubes', 'hhs_vortex'}:
            return False
        magnet = processing.get('magnet') or {}
        if isinstance(magnet, dict) and magnet.get('execution') == 'local_model_only':
            return not (processing.keys() - {'magnet'} or configuration.get('motion'))
        return True

    def instrument_drivers(self, mode, *, local_vortex=False):
        if mode not in ('simulation', 'physical'):
            raise MethodPreparationError('HAM_MODE_INVALID', 'Explicit execution mode required')
        return {kind: operations for name, kind, operations, _ in self.modules}

    def validate(self, configuration):
        processing = configuration.get('processing', {})
        if not isinstance(processing, dict) or set(processing) - {name for name, _, _, _ in self.modules}:
            raise MethodPreparationError('HAM_PROCESSING_CONFIGURATION_INVALID', 'Unknown processing configuration')
        ids = []
        for name, _, _, validator in self.modules:
            if name == 'hhs':
                from culsma_driver_hamilton.instruments.heater_shaker.pool import HamiltonHHSPoolInteractor
                ids.extend(s['module_id'] for s in HamiltonHHSPoolInteractor().settings(configuration))
            else:
                settings = validator().validate(configuration)
                if settings is not None:
                    ids.append(settings['module_id'])
        if len(set(ids)) != len(ids):
            raise MethodPreparationError('HAM_PROCESSING_MODULE_ID_DUPLICATE', 'Processing modules require distinct identities')

    def capabilities(self, configuration):
        self.validate(configuration)
        result = {}
        for _, _, _, validator in self.modules:
            for capability, modules in validator().capabilities(configuration).items():
                result.setdefault(capability, {}).update(modules)
        if self.can_compose_method(configuration):
            for modules in result.values():
                for module in modules.values():
                    if 'plates_per_round' in module:
                        module.setdefault('round_exchange', 'native_method')
        return result

    def normalize(self, configuration):
        """Store compatibility independently of replaceable sample identities."""
        from copy import deepcopy
        from .processing_labware_interactor import HamiltonProcessingLabwareInteractor
        self.validate(configuration)
        value = deepcopy(configuration)
        owner = HamiltonProcessingLabwareInteractor()
        for name, settings in value.get('processing', {}).items():
            for entry in settings if isinstance(settings, list) else [settings]:
                entry['labware_models'] = owner.compatible_models(configuration, entry,
                    'HAM_PROCESSING_COMPATIBILITY_INVALID', tubes=name in ('cytomat_tubes', 'hhs_vortex'))
                entry.pop('labware', None)
        return value
