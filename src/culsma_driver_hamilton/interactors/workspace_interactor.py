"""Offline workspace description shared by execution and experiment preview."""
from copy import deepcopy
from ..layout_models import HamiltonLayoutCatalogue
from .device_layout_interactor import HamiltonDeviceLayoutInteractor
from culsma_driver_hamilton.instruments.plate_transport.interactors import HamiltonMotionConfigurationInteractor
from .processing_interactor import HamiltonProcessingConfigurationInteractor


class HamiltonWorkspaceInteractor:
    def __init__(self, configuration, layout_profile, transfer_assessor=None):
        from culsma_driver_hamilton.instruments.pipetting.aspiration.preflight import HamiltonAspirationPreflightInteractor
        self.transfer_assessor = (HamiltonAspirationPreflightInteractor(configuration, layout_profile)
                                  if transfer_assessor is None else transfer_assessor)
        self.configuration = configuration
        self.layout_profile = layout_profile
        self.device_layout = HamiltonDeviceLayoutInteractor(layout_profile)
        self.motion_settings = HamiltonMotionConfigurationInteractor().validate(configuration)

    def describe(self):
        models = {m.model_id: m for m in HamiltonLayoutCatalogue.models}
        layout = self.configuration['layout']
        from .hardware_resolution_interactor import HamiltonHardwareResolutionInteractor
        resolver = HamiltonHardwareResolutionInteractor()
        mounted = resolver.resolve(self.configuration)
        locations = []
        placements = self.device_layout.execute(layout)
        for name, item in placements.items():
            if name not in self.configuration['execution']['capacities_uL'] or (mounted and name == mounted.endpoint):
                continue
            model = models[item['model']]
            mapped = {native: logical for logical, native in self.configuration.get('well_positions', {}).get(name, {}).items()}
            # Reagent-vessel aspiration points share one liquid inventory.
            positions = self.device_layout.positions(model.model_id)
            for native in positions:
                logical = mapped.get(native, native)
                locations.append({'labware': name, 'well': logical,
                    'kinds': ['well'] if native in mapped else ['tube'],
                    'geometry': list(model.geometry) if model.geometry else None,
                    'capacity_uL': self.configuration['execution']['capacities_uL'][name],
                    'model': model.model_id, 'display': self.presentation(model.model_id),
                    **({'occupancy_group': 'reservoir'} if model.model_id in
                       {'RGT_200ml_A00', 'RGT_CONT_60ML_BC_A00'} else {}),
                    'placement': {'carrier': item['carrier'], 'track': item['track'], 'site': item['site'],
                                  'orientation': 'Use the commissioned native labware orientation',
                                  **{key:item[key] for key in ('native_origin_mm','native_angle_deg') if key in item},
                                  **({'route_profile': self.motion_settings['profile_id'],
                                      'native_origin_mm': [691.7,152.5,182.7]}
                                     if self.motion_settings is not None and name == self.motion_settings['labware'] else {})}})
        tips = self.configuration['execution']['tips']
        tip_location = placements.get(tips['labware'])
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        tip_addresses = HamiltonTipInventoryInteractor().addresses(tips)
        racks = tuple(dict.fromkeys(rack for rack, _ in tip_addresses))
        configured = 'tip_methods' in self.configuration['execution']
        if tip_location is not None and any(rack not in placements or (not configured and placements[rack]['model'] != tip_location['model']) for rack in racks):
            raise ValueError('HAM_BUNDLE_TIPS_INVALID: Tip pool must use installed racks of the same model')
        supplies=[] if tip_location is None else [{'id': tips['labware'], 'kind': 'tips', 'available': len(tips['available_positions']),
            'required':None,'requirement_status':'checked_during_driver_preparation','model':tip_location['model'],
            'carrier':tip_location['carrier'],'site':tip_location['site'],'track':tip_location['track'],
            'positions':list(tips['available_positions']), 'display':self.presentation(tip_location['model'])}]
        if supplies and len(racks) > 1:
            supplies[0]['racks'] = [{'id': rack, 'model': placements[rack]['model'],
                'carrier': placements[rack]['carrier'], 'site': placements[rack]['site'],
                'track': placements[rack]['track'],
                'positions': [position for owner, position in tip_addresses if owner == rack]} for rack in racks]
        if supplies:
            tip_model = models[tip_location['model']]
            if tip_model.tip_capacity_uL is not None:
                supplies[0]['tip_capacity_uL'] = tip_model.tip_capacity_uL
        if configured:
            resources = HamiltonTipInventoryInteractor().resources(self.configuration['execution'])
            supplies = [{'id': rack, 'kind': 'tips', 'available': len(positions),
                'required': None, 'requirement_status': 'checked_during_driver_preparation',
                'model': placements[rack]['model'], 'positions': positions,
                'display': self.presentation(placements[rack]['model']),
                'tip_capacity_uL': models[placements[rack]['model']].tip_capacity_uL,
                **{key: placements[rack][key] for key in ('carrier','site','track')}}
                for rack, positions in resources.items()]
        from .device_setup_interactor import HamiltonDeviceSetupInteractor
        rules = self.transfer_assessor.simulation_rules(self.configuration['execution']['capacities_uL'], racks)
        return {**({'aspiration_methods': rules} if rules else {}), 'schema': 'culsma_workspace_catalogue_v1', 'locations': locations,
                'device_id': self.configuration['device_id'],
                'configuration_revision': HamiltonDeviceSetupInteractor.configuration_revision(self.configuration),
                'processing_capabilities': HamiltonProcessingConfigurationInteractor().capabilities(self.configuration),
                'preferred_bindings': deepcopy(self.configuration.get('bindings', {})),
                'layout': self.layout_profile.loading_layout(layout),
                'supplies': supplies, **({'installed_fixtures': [resolver.fixture(mounted)]} if mounted else {}),
                'source': 'declared_configuration', 'physical_observation': False}

    def presentation(self, model_id):
        model = next((m for m in HamiltonLayoutCatalogue.models if m.model_id == model_id), None)
        if model is not None and model.tip_capacity_uL is not None:
            return {'label': model.label, 'kind': 'tips'}
        kinds = { 'RGT_200ml_A00':'reservoir',
                 'RGT_CONT_60ML_BC_A00':'reservoir', 'ABg_96_VB_DWP_2200ul':'plate',
                 'Ham_DW_Rgt_96_L':'plate'}
        default = 'plate' if model is not None and model.geometry is not None else 'tube' if model is not None and model.position_ids else 'container'
        return {'label': model.label if model else 'Container', 'kind': kinds.get(model_id, default)}


class HamiltonWorkspaceReadInteractor:
    def __init__(self, setup, layout_profile):
        self.setup, self.layout_profile = setup, layout_profile

    def execute(self, path):
        return HamiltonWorkspaceInteractor(self.setup.execute(path), self.layout_profile).describe()
