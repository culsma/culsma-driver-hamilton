"""Admit a driver-owned setup and expose canonical OS addresses, not native indices."""
from culsma_driver_hamilton.instruments.pipetting.tips.configuration import TipConfiguration
from ..layout_models import HamiltonLayoutCatalogue
from ..models import MethodPreparationError
from .configuration_profile_interactor import HamiltonConfigurationProfileInteractor
from .device_layout_interactor import HamiltonDeviceLayoutInteractor
from math import isfinite
import re


class HamiltonDeviceSetupInteractor:
    def __init__(self, repository, layout_profile=None):
        self.repository = repository
        self.layout = HamiltonDeviceLayoutInteractor(layout_profile or HamiltonConfigurationProfileInteractor())

    @staticmethod
    def configuration_revision(configuration):
        """One identity for execution and offline workspace checks; no secret values."""
        from hashlib import sha256
        import json
        public = {k: v for k, v in configuration.items() if k not in ('agent', 'execution_selection')}
        from ..repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
        profiles = FileHamiltonHardwareProfileRepository()
        public['hardware_profile_index_sha256'] = profiles.index_sha256
        if 'venus' not in configuration and 'agent' in configuration:
            public['connection'] = {key: configuration['agent'].get(key)
                                    for key in ('url', 'ca_file', 'credential_environment')}
        return sha256(json.dumps(public, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def execute(self, path):
        value = self.repository.read(path)
        return self.validate(value)

    def validate(self, value):
        fields = {'schema','device_id','mode','layout','execution','bindings','well_positions'}
        if (not isinstance(value,dict) or not fields <= set(value) or set(value) - fields - {'processing','motion','execution_strategy','simulation_clock','execution_selection','hardware_profiles','agent','venus','pipetting_backend'} or value['schema'] != 'culsma_hamilton_device_v1'
                or value['mode'] not in ('simulation','physical')
                or not isinstance(value['device_id'],str) or not value['device_id']
                or any(not isinstance(value[key],dict) for key in ('layout','execution','bindings','well_positions'))
                or any(not isinstance(value.get(key, {}), dict) for key in ('agent', 'venus'))):
            raise MethodPreparationError('HAM_DEVICE_CONFIGURATION_INVALID','Explicit Hamilton device configuration required')
        if value.get('pipetting_backend', 'venus_sdk') != 'venus_sdk':
            raise MethodPreparationError('HAM_PIPETTING_BACKEND_INVALID', 'Select venus_sdk and regenerate the method')
        selection = value.get('execution_selection')
        if selection is not None and (not isinstance(selection, dict) or set(selection) != {'mode', 'simulator'}
                or selection['mode'] != value['mode']
                or (value['mode'] == 'physical' and selection['simulator'] is not None)
                or (value['mode'] == 'simulation' and selection['simulator'] not in ('venus', 'local_model', 'python_sdk'))):
            raise MethodPreparationError('HAM_EXECUTION_SELECTION_INVALID', 'OS selection and device mode must agree')
        if value.get('execution_strategy', 'stepwise') not in ('stepwise', 'batch'):
            raise MethodPreparationError('HAM_EXECUTION_STRATEGY_INVALID', 'Use stepwise or batch')
        from .simulation_clock_interactor import HamiltonSimulationClockInteractor
        HamiltonSimulationClockInteractor(value)
        models = {m.model_id:m for m in HamiltonLayoutCatalogue.models}
        placements = self.layout.execute(value['layout'])
        if 'selection_positions' in value['execution']['tips']:
            if 'tip_methods' not in value['execution']:
                raise MethodPreparationError('HAM_TIP_METHOD_MISSING', 'Position selection requires identity-bearing tip methods')
            from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
            HamiltonTipInventoryInteractor().selected(value['execution']['tips'], value['execution']['tips']['available_positions'])
        if 'tip_methods' in value['execution']:
            from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
            addresses = HamiltonTipInventoryInteractor().addresses(value['execution']['tips'])
            if any(rack not in placements or position not in self.layout.positions(placements[rack]['model'])
                   for rack, position in addresses):
                raise MethodPreparationError('HAM_BUNDLE_TIPS_INVALID', 'Tip stock must refer to installed positions')
            TipConfiguration().methods(value['execution'], models)
            TipConfiguration().capabilities(value['execution'], placements, models, addresses)
        from .hardware_resolution_interactor import HamiltonHardwareResolutionInteractor
        resolver = HamiltonHardwareResolutionInteractor()
        mounted = resolver.resolve(value)
        if mounted is not None:
            from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor
            exporter = self.layout.profile.exporter
            resolver.mounted_layout(value['layout'], mounted,
                HamiltonLayoutSnapshotInteractor(exporter.archive, exporter.repository))
        capacities = value['execution'].get('capacities_uL',{})
        if (not isinstance(capacities,dict) or any(type(v) not in (int,float) or not isfinite(v) or v<=0 for v in capacities.values())):
            raise MethodPreparationError('HAM_DEVICE_CAPACITY_INVALID','Positive finite declared capacities required')
        if any(name not in placements or models[placements[name]['model']].tip_capacity_uL is not None for name in capacities):
            raise MethodPreparationError('HAM_DEVICE_CAPACITY_INVALID','Capacities require supported liquid labware')
        for name, capacity in capacities.items():
            model = models[placements[name]['model']]
            if model.validation_scope == 'custom_simulation_candidate' and value['mode'] != 'simulation':
                raise MethodPreparationError('HAM_LABWARE_COMMISSIONING_REQUIRED', name)
            if model.maximum_volume_uL is not None and capacity > model.maximum_volume_uL:
                raise MethodPreparationError('HAM_DEVICE_CAPACITY_EXCEEDS_MODEL', name)
        capacities = dict(capacities)
        well_positions = dict(value['well_positions'])
        processing = value.get('processing')
        hhs = processing.get('hhs') if isinstance(processing, dict) else None
        hhs_endpoints = {s.get('transport_endpoint') for s in (hhs if isinstance(hhs, list) else [hhs])
                         if isinstance(s, dict) and s.get('loading') == 'robot_transport_simulation'}
        for name, placement in self.layout.default_liquid_placements(value['layout'], placements).items():
            model = models[placement['model']]
            # A transport endpoint describes where a plate can go; it does not load a plate.
            if (name in hhs_endpoints or (mounted is not None and name == mounted.endpoint)
                    or name in capacities or model.maximum_volume_uL is None
                    or (model.validation_scope == 'custom_simulation_candidate' and value['mode'] != 'simulation')):
                continue
            capacities[name] = model.maximum_volume_uL
            mapping = self.layout.well_mapping(model)
            if mapping:
                well_positions.setdefault(name, mapping)
        value = {**value, 'execution': {**value['execution'], 'capacities_uL': capacities},
                 'well_positions': well_positions}
        for allocation, address in value['bindings'].items():
            if (not isinstance(allocation,str) or not allocation or not isinstance(address,dict)
                    or set(address) != {'labware','well'}
                    or any(not isinstance(v,str) or not v for v in address.values())):
                raise MethodPreparationError('HAM_DEVICE_BINDING_INVALID','Allocation identities and canonical addresses required')
            labware = placements.get(address['labware'],{})
            model = models.get(labware.get('model'))
            if model is None or address['labware'] not in capacities or type(capacities[address['labware']]) not in (int,float):
                raise MethodPreparationError('HAM_DEVICE_BINDING_INVALID',address['labware'])
        for name, mapping in value['well_positions'].items():
            model = models.get(placements.get(name,{}).get('model'))
            if model is None or model.geometry is None or not isinstance(mapping,dict):
                raise MethodPreparationError('HAM_DEVICE_WELL_MAP_INVALID',name)
            for key,native in mapping.items():
                match = re.fullmatch(r'([A-Z])([1-9][0-9]*)',key) if isinstance(key,str) else None
                valid_position = (match is not None and ord(match[1])-65 < model.geometry[0]
                                  and int(match[2]) <= model.geometry[1])
                valid_native = (native == key if model.model_id == 'ABg_96_VB_DWP_2200ul' else
                    isinstance(native, str) and re.fullmatch(r'[1-9][0-9]*', native) is not None
                    and 1 <= int(native) <= model.geometry[0]*model.geometry[1])
                if not valid_position or not valid_native:
                    raise MethodPreparationError('HAM_DEVICE_WELL_MAP_INVALID',name)
            if len(set(mapping.values())) != len(mapping):
                raise MethodPreparationError('HAM_DEVICE_WELL_MAP_INVALID',name)
        from .processing_interactor import HamiltonProcessingConfigurationInteractor
        value = HamiltonProcessingConfigurationInteractor().normalize(value)
        from culsma_driver_hamilton.instruments.plate_transport.interactors import HamiltonMotionConfigurationInteractor
        HamiltonMotionConfigurationInteractor().validate(value)
        return resolver.normalize(value)
