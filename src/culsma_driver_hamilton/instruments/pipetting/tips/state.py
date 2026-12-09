"""Run-local tip state, restored from the host ledger and updated by device receipts.

This component owns no database, device backend or OS scheduling policy.
"""
from copy import deepcopy
from hashlib import sha256
import json
from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonTipState:
    def __init__(self, configuration):
        self.configuration = deepcopy(configuration)
        self.tip_resource = configuration['execution']['tips']['labware'] or configuration['device_id'] + ':unconfigured-tips'
        self.reset()

    def reset(self):
        self.next_tip_index = 0
        self.tip_load_id = 'initial'
        self.tip_consumption = {}
        self.tip_load_ids = {}
        self.tip_positions = list(self.configuration['execution']['tips']['available_positions'])

    def remaining_tip_positions(self):
        if 'tip_methods' not in self.configuration['execution']:
            return self.tip_positions[self.next_tip_index:]
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        return HamiltonTipInventoryInteractor().remaining(self.configuration['execution'],
                                                          self.tip_positions, self.tip_consumption)

    def tip_stock_fingerprint(self):
        return sha256(json.dumps({'positions': self.remaining_tip_positions(), 'loads': self.tip_load_ids},
                                 sort_keys=True).encode()).hexdigest()

    def tip_requirements(self, prepared):
        return deepcopy(prepared.report.get('tip_resource_requirements', {self.tip_resource: prepared.tip_count}))

    def record_tip_consumption(self, prepared, outcome, count, evidence):
        if 'tip_selections' not in prepared.report:
            self.next_tip_index += count
            return {self.tip_resource: count} if count else {}
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        receipts = HamiltonTipInventoryInteractor().confirmed_pickups(prepared.report['tip_selections'], outcome, evidence)
        confirmed = {}
        for row in receipts:
            confirmed[row['rack']] = confirmed.get(row['rack'], 0) + 1
        for rack, used in confirmed.items():
            self.tip_consumption[rack] = self.tip_consumption.get(rack, 0) + used
        self.next_tip_index += sum(confirmed.values())
        return confirmed

    def restore_supply_loads(self, loads):
        if 'tip_methods' in self.configuration['execution']:
            from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
            resources = HamiltonTipInventoryInteractor().resources(self.configuration['execution'])
            positions, identities = [], {}
            for rack, available in resources.items():
                load = loads.get(rack)
                selected = list(load['positions']) if load else available
                if len(set(selected)) != len(selected) or not set(selected) <= set(available):
                    raise MethodPreparationError('HAM_TIP_LOAD_INVALID', f'Invalid positions for {rack}')
                positions.extend(f'{rack}/{p}' for p in selected)
                identities[rack] = load['request_id'] if load else 'initial'
            self.tip_positions, self.tip_load_ids = positions, identities
            self.tip_load_id = sha256(json.dumps(identities, sort_keys=True).encode()).hexdigest()
            return
        load=loads.get(self.tip_resource)
        positions=list(load['positions']) if load else list(self.configuration['execution']['tips']['available_positions'])
        if not positions or not set(positions)<=set(self.configuration['execution']['tips']['available_positions']):
            raise MethodPreparationError('HAM_TIP_LOAD_INVALID','Tip load positions do not match the installed source')
        self.tip_positions=positions
        self.tip_load_id=load['request_id'] if load else 'initial'

    def restore_consumables(self, consumption):
        if 'tip_methods' in self.configuration['execution']:
            from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
            HamiltonTipInventoryInteractor().remaining(self.configuration['execution'], self.tip_positions, consumption)
            self.tip_consumption = dict(consumption)
            self.next_tip_index = sum(consumption.values())
            return
        count = consumption.get(self.tip_resource,0)
        if (set(consumption)-{self.tip_resource} or type(count) is not int
                or not 0 <= count <= len(self.tip_positions)):
            raise MethodPreparationError('HAM_DEVICE_CONSUMPTION_INVALID','Invalid confirmed tip consumption')
        self.next_tip_index = count

