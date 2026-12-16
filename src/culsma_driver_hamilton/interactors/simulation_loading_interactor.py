"""Translate declared initial loading against the configured Hamilton workspace.

Only starting quantities are imported. Actions and outcomes remain independently
decoded and executed by the local model; persistent test fixtures are untouched.
"""
from culsma_driver_hamilton.instruments.pipetting.tips.configuration import TipConfiguration
from copy import deepcopy
from decimal import Decimal

from ..simulation.models import SimulationError


class HamiltonSimulationLoadingInteractor:
    def build_loadout(self, template, configuration, catalogue, loadout, supplies):
        raw = deepcopy(template)
        self.configure_tip_methods(raw, configuration)
        from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
        raw['profile']['available_channels'] = list(HamiltonMultichannel().channels(configuration)['available'])
        tip_models = configuration['execution']['channel'].get('head96', {}).get('tip_models', {})
        from culsma_driver_hamilton.instruments.pipetting.liquid_methods import HamiltonLiquidMethods
        from .device_layout_interactor import HamiltonAddressing, HamiltonDeviceLayoutInteractor
        methods = HamiltonLiquidMethods(configuration['execution'], {name: p['model'] for name, p in HamiltonDeviceLayoutInteractor.project(configuration['layout']).items()})
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        racks = {rack for rack, _ in HamiltonTipInventoryInteractor().addresses(configuration['execution']['tips'])}
        raw['profile']['liquid_classes'] = list(dict.fromkeys([*raw['profile']['liquid_classes'],
            *(liquid for rack in sorted(racks) for liquid in methods.classes_for(rack))]))
        if tip_models:
            raw['profile']['head96_liquid_classes'] = {liquid: original for model in tip_models.values()
                for original, liquid in model['liquid_classes'].items() if original in raw['profile']['liquid_classes']}
        old = raw['state']
        aliases, vessels, groups, owners = {}, {}, {}, {}
        locations = {(p['labware'], p['well']): p for p in catalogue['locations']}
        for address, location in locations.items():
            labware, well = address
            native = HamiltonAddressing.native_position(configuration.get('well_positions'), labware, well, model=location['model'])
            # A reservoir's aspiration points refer to the same physical vessel.
            group = (labware, 'reservoir') if location['display']['kind'] == 'reservoir' else address
            if group not in groups:
                key = old['aliases'].get(labware + '/' + native, 'loading:' + labware + '/' + native)
                if key in owners and owners[key] != group:
                    key = 'loading:' + labware + '/' + native
                owners[key] = group
                groups[group] = key
                vessels[key] = {'capacity_uL': str(location['capacity_uL']), 'volume_uL': '0'}
            aliases[labware + '/' + native] = groups[group]
        # Reservoir access points are geometry aliases, not separate loads.
        from .device_layout_interactor import HamiltonDeviceLayoutInteractor
        for name, placement in HamiltonDeviceLayoutInteractor.project(configuration['layout']).items():
            model = HamiltonDeviceLayoutInteractor.models[placement['model']]
            if model.model_id not in HamiltonDeviceLayoutInteractor.shared_vessels:
                continue
            owner = groups.get((name, 'reservoir'))
            if owner is not None:
                positions = model.position_ids or tuple(str(i+1) for i in range(model.geometry[0]*model.geometry[1]))
                aliases.update({name+'/'+position:owner for position in positions})
        assigned = set()
        for item in loadout:
            for container in item['containers']:
                address = (item['labware'], container['well'])
                location = locations.get(address)
                if location is None or item['model'] != location['model']:
                    raise SimulationError('HAM_SIMULATION_LOADING_LOCATION_INVALID', '/'.join(address))
                native = HamiltonAddressing.native_position(configuration.get('well_positions'), *address, model=location['model'])
                key = aliases[address[0] + '/' + native]
                if key in assigned:
                    raise SimulationError('HAM_SIMULATION_LOADING_CONFLICT', '/'.join(address))
                assigned.add(key)
                value = container['volume_uL']
                if type(value) not in (int, float) or not Decimal(str(value)).is_finite():
                    raise SimulationError('HAM_SIMULATION_LOADING_VOLUME_INVALID', '/'.join(address))
                volume = Decimal(str(value))
                if not 0 <= volume <= Decimal(vessels[key]['capacity_uL']):
                    raise SimulationError('HAM_SIMULATION_LOADING_VOLUME_INVALID', '/'.join(address))
                vessels[key]['volume_uL'] = str(volume)
        tips = configuration['execution']['tips']
        declared = [s for s in supplies if s['kind'] == 'tips']
        expected = {s['id']:(s['model'], s['positions']) for s in catalogue['supplies'] if s['kind'] == 'tips'}
        if (len(declared) != len(expected)
                or {s['id']:(s['model'],s['positions']) for s in declared} != expected):
            raise SimulationError('HAM_SIMULATION_LOADING_TIPS_INVALID')
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        old.update(vessels=vessels, aliases=aliases,
            available_tips=['/'.join(address) for address in HamiltonTipInventoryInteractor().addresses(tips)])
        if catalogue.get('aspiration_methods'):
            raw['profile']['aspiration_methods'] = deepcopy(catalogue['aspiration_methods'])
        self.configure_peripherals(raw, configuration)
        self.configure_tube_incubator(raw, configuration)
        self.configure_tube_vortex(raw, configuration)
        if tip_models and 'Head96/default_waste' not in raw['state']['waste_positions']:
            raw['state']['waste_positions'].append('Head96/default_waste')
        return raw

    def configure_tip_methods(self, raw, configuration):
        """Carry installed model ranges into the independently checked liquid model."""
        execution = configuration['execution']
        if 'tip_methods' not in execution:
            return
        from .device_layout_interactor import HamiltonDeviceLayoutInteractor
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        from culsma_driver_hamilton.instruments.pipetting.liquid_methods import HamiltonLiquidMethods
        placements = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
        addresses = HamiltonTipInventoryInteractor().addresses(execution['tips'])
        tips = TipConfiguration().capabilities(execution, placements, HamiltonDeviceLayoutInteractor.models, addresses)
        methods = HamiltonLiquidMethods(execution, {name:p['model'] for name,p in placements.items()})
        raw['profile']['tip_methods'] = {tip.resource_id: dict(minimum_uL=tip.minimum_uL,
            maximum_uL=tip.maximum_uL,capacity_uL=tip.capacity_uL,
            liquid_classes=list(methods.classes_for(tip.resource_id))) for tip in tips}
        if tips:
            raw['profile'].update(min_volume_uL=str(min(t.minimum_uL for t in tips)),
                max_volume_uL=str(max(t.maximum_uL for t in tips)),
                tip_capacity_uL=str(max(t.capacity_uL for t in tips)),
                volume_resolution_uL=str(execution['channel']['volume_resolution_uL']))

    def configure_peripherals(self, raw, configuration):
        """Use the station's installed modules, including for old bundled templates."""
        from .processing_interactor import HamiltonProcessingConfigurationInteractor
        processing = configuration.get('processing', {})
        validators = {name: validator for name, _, _, validator in HamiltonProcessingConfigurationInteractor.modules}
        defaults = {'hig': 'declared_simulation_fixture_r1', 'hhs': 'vantage_b1_device5_fixture_r1',
                    'cytomat': 'c5_com1_slot1_fixture_r1', 'magnetic': 'local_passive_magnet_v1'}
        raw['state'].pop('plate_locations', None)
        raw['profile'].pop('hhs_modules', None)
        for key in ('cytomat_tubes', 'hhs_vortex'):
            if key not in processing:
                raw['profile'].pop(key, None)
        for profile_key, module_key in (('hig', 'centrifuge'), ('hhs', 'hhs'),
                                        ('cytomat', 'cytomat'), ('magnetic', 'magnet')):
            if module_key not in processing:
                raw['profile'].pop(profile_key, None)
                continue
            if module_key == 'hhs' and isinstance(processing[module_key], list):
                from culsma_driver_hamilton.instruments.heater_shaker.pool import HamiltonHHSPoolInteractor
                entries = [s for s in HamiltonHHSPoolInteractor().settings(configuration) if s['labware']]
                profiles = {s['module_id']: {'profile_id': defaults['hhs'], 'labware': s['labware'][0],
                    'labwares': list(s['labware']), **{k: s[k] for k in ('connection_type','device_count','device_index','peripherybox_node')}}
                    for s in entries}
                if profiles:
                    raw['profile']['hhs_modules'] = profiles
                settings = ({**entries[0], 'labware': list(dict.fromkeys(p for s in entries for p in s['labware']))}
                            if entries else {'labware': []})
            else:
                settings = validators[module_key]().validate(configuration)
            plates = settings['labware']
            if not plates:
                raw['profile'].pop(profile_key, None)
                continue
            profile = {'profile_id': defaults[profile_key]}
            raw['profile'][profile_key] = profile
            profile.update(labware=plates[0], labwares=list(plates))
            if profile_key == 'hig' and configuration.get('motion') is not None:
                profile['profile_id'] = configuration['motion']['profile_id']
            if profile_key == 'hhs':
                profile.update({key: settings[key] for key in ('connection_type', 'device_count', 'device_index', 'peripherybox_node')})
            if profile_key == 'cytomat':
                if settings.get('transport_profile') == 'c5_native_instance_exchange_v1':
                    profile['profile_id'] = settings['transport_profile']
                from ..execution_context import HamiltonExecutionContext
                profile.update(port=HamiltonExecutionContext(configuration['mode']).cytomat_port(settings),
                               stacker=settings['stacker'], level=settings['level'])
            if profile_key == 'magnetic':
                profile['module_id'] = settings['module_id']
            raw['state'].setdefault('plate_locations', {}).update({name: 'deck:' + name for name in plates})
            if profile_key == 'cytomat':
                raw['state'].setdefault('cytomat_slots', {})
        if not any(raw['profile'].get(key) for key in ('hig', 'hhs', 'cytomat', 'magnetic')):
            raw['state'].pop('plate_locations', None)
        if 'cytomat' not in raw['profile'] and 'cytomat_tubes' not in processing:
            raw['state'].pop('cytomat_slots', None)

    def configure_tube_vortex(self, raw, configuration):
        from culsma_driver_hamilton.instruments.heater_shaker.tube_vortex import HamiltonTubeVortexConfigurationInteractor
        settings = HamiltonTubeVortexConfigurationInteractor().validate(configuration)
        if settings is None or not settings['labware']:
            raw['profile'].pop('hhs_vortex', None)
            return
        raw['profile']['hhs_vortex'] = {'labwares': list(settings['labware']), 'positions': list(settings['positions'])}

    def configure_tube_incubator(self, raw, configuration):
        """Carry an explicit local tube-holder configuration into this run's model.

        This does not discover instruments or infer physical holder geometry.
        The independently decoded model still validates every operation.
        """
        settings = configuration.get('processing', {}).get('cytomat_tubes')
        if settings is None:
            return
        from culsma_driver_hamilton.instruments.incubator.tubes import HamiltonCytomatTubeConfigurationInteractor
        settings = HamiltonCytomatTubeConfigurationInteractor().validate(configuration)
        if not settings['labware']:
            raw['profile'].pop('cytomat_tubes', None)
            if 'cytomat' not in raw['profile']:
                raw['state'].pop('cytomat_slots', None)
            return
        declared = {name: deepcopy(settings['holder_positions']) for name in settings['labware']}
        raw['profile']['cytomat_tubes'] = declared
        raw['state'].setdefault('cytomat_slots', {})
