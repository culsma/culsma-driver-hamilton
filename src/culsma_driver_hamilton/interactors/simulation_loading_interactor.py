"""Translate declared initial loading against the configured Hamilton workspace.

Only starting quantities are imported. Actions and outcomes remain independently
decoded and executed by the local model; persistent test fixtures are untouched.
"""
from copy import deepcopy
from decimal import Decimal

from ..simulation.models import SimulationError


class HamiltonSimulationLoadingInteractor:
    def build_loadout(self, template, configuration, catalogue, loadout, supplies):
        raw = deepcopy(template)
        old = raw['state']
        aliases, vessels, groups, owners = {}, {}, {}, {}
        locations = {(p['labware'], p['well']): p for p in catalogue['locations']}
        for address, location in locations.items():
            labware, well = address
            native = configuration.get('well_positions', {}).get(labware, {}).get(well, well)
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
        assigned = set()
        for item in loadout:
            for container in item['containers']:
                address = (item['labware'], container['well'])
                location = locations.get(address)
                if location is None or item['model'] != location['model']:
                    raise SimulationError('HAM_SIMULATION_LOADING_LOCATION_INVALID', '/'.join(address))
                native = configuration.get('well_positions', {}).get(address[0], {}).get(address[1], address[1])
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
        if (len(declared) != 1 or declared[0]['id'] != tips['labware']
                or declared[0]['positions'] != tips['available_positions']
                or declared[0]['model'] != catalogue['supplies'][0]['model']):
            raise SimulationError('HAM_SIMULATION_LOADING_TIPS_INVALID')
        from .tip_inventory_interactor import HamiltonTipInventoryInteractor
        old.update(vessels=vessels, aliases=aliases,
            available_tips=['/'.join(address) for address in HamiltonTipInventoryInteractor().addresses(tips)])
        if catalogue.get('aspiration_methods'):
            raw['profile']['aspiration_methods'] = deepcopy(catalogue['aspiration_methods'])
        self.configure_tube_incubator(raw, configuration)
        self.configure_tube_vortex(raw, configuration)
        return raw

    def configure_tube_vortex(self, raw, configuration):
        from .tube_vortex_interactor import HamiltonTubeVortexConfigurationInteractor
        settings = HamiltonTubeVortexConfigurationInteractor().validate(configuration)
        if settings is None:
            return
        declared = {'labware': settings['labware'], 'positions': list(settings['positions'])}
        if raw['profile'].get('hhs_vortex', declared) != declared:
            raise SimulationError('HAM_LOCAL_HHS_VORTEX_PROFILE_CONFLICT')
        raw['profile']['hhs_vortex'] = declared

    def configure_tube_incubator(self, raw, configuration):
        """Carry an explicit local tube-holder configuration into this run's model.

        This does not discover instruments or infer physical holder geometry.
        The independently decoded model still validates every operation.
        """
        settings = configuration.get('processing', {}).get('cytomat_tubes')
        if settings is None:
            return
        from .cytomat_tube_interactor import HamiltonCytomatTubeConfigurationInteractor
        settings = HamiltonCytomatTubeConfigurationInteractor().validate(configuration)
        declared = {settings['labware']: deepcopy(settings['holder_positions'])}
        existing = raw['profile'].get('cytomat_tubes')
        if existing is not None and existing != declared:
            raise SimulationError('HAM_LOCAL_CYTOMAT_TUBE_PROFILE_CONFLICT')
        raw['profile']['cytomat_tubes'] = declared
        raw['state'].setdefault('cytomat_slots', {})
