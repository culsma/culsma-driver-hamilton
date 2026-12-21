"""Run-local tip state, restored from the host ledger and updated by device receipts.

This component owns no database, device backend or OS scheduling policy.
"""
from copy import deepcopy
from .models import TipDisposal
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
        self.position_consumption = {}
        self.blocked_positions = set()
        self.last_pickup_positions = {}
        self.last_returned_positions = {}
        self.tip_load_ids = {}
        self.tip_positions = list(self.configuration['execution']['tips']['available_positions'])

    def remaining_tip_positions(self):
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        inventory = HamiltonTipInventoryInteractor()
        if 'tip_methods' not in self.configuration['execution']:
            remaining = self.tip_positions[self.next_tip_index:]
        else:
            legacy = {rack: count - self.position_consumption.get(rack, 0) for rack, count in self.tip_consumption.items()}
            remaining = inventory.remaining(self.configuration['execution'], self.tip_positions, legacy,
                                            installed_resources=inventory.position_choices(self.configuration))
        remaining = [p for p in remaining if (p if '/' in p else f'{self.tip_resource}/{p}') not in self.blocked_positions]
        updated = {rack for rack, load_id in self.tip_load_ids.items() if load_id != 'initial'}
        return inventory.selected(self.configuration['execution']['tips'], remaining, updated_racks=updated)

    def tip_stock_fingerprint(self):
        return sha256(json.dumps({'positions': self.remaining_tip_positions(), 'loads': self.tip_load_ids},
                                 sort_keys=True).encode()).hexdigest()

    def preparation_settings(self):
        from .inventory import HamiltonTipInventoryInteractor
        return HamiltonTipInventoryInteractor().preparation_settings(
            self.configuration['execution'], self.remaining_tip_positions())

    def tip_requirements(self, prepared):
        return deepcopy(prepared.report.get('tip_resource_requirements', {self.tip_resource: prepared.tip_count}))

    def record_tip_consumption(self, prepared, outcome, count, evidence):
        self.last_pickup_positions = {}
        self.last_returned_positions = {}
        if 'tip_selections' not in prepared.report:
            self.next_tip_index += count
            return {self.tip_resource: count} if count else {}
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        receipts = HamiltonTipInventoryInteractor().confirmed_pickups(prepared.report['tip_selections'], outcome, evidence)
        self.last_pickup_positions = HamiltonTipInventoryInteractor().pickup_positions(receipts)
        if prepared.report.get('tip_disposal') == TipDisposal.RETURN_TO_ORIGIN:
            self.last_returned_positions = HamiltonTipInventoryInteractor().confirmed_returns(
                prepared.report['tip_selections'], self.last_pickup_positions, evidence)
        confirmed = {}
        for row in receipts:
            confirmed[row['rack']] = confirmed.get(row['rack'], 0) + 1
        self.blocked_positions.update(f"{row['rack']}/{row['position']}" for row in receipts)
        for rack, used in confirmed.items():
            self.tip_consumption[rack] = self.tip_consumption.get(rack, 0) + used
            self.position_consumption[rack] = self.position_consumption.get(rack, 0) + used
        self.next_tip_index += sum(confirmed.values())
        return confirmed

    def receipt_positions(self):
        fields = {'consumable_positions': deepcopy(self.last_pickup_positions)}
        if self.last_returned_positions:
            fields['returned_tip_positions'] = deepcopy(self.last_returned_positions)
        return fields

    def restore_supply_loads(self, loads):
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        choices = HamiltonTipInventoryInteractor().position_choices(self.configuration)
        if 'tip_methods' in self.configuration['execution']:
            resources = HamiltonTipInventoryInteractor().initial_stock(self.configuration)
            positions, identities = [], {}
            for rack, available in resources.items():
                load = loads.get(rack)
                selected = list(load['positions']) if load else available
                if len(set(selected)) != len(selected) or not set(selected) <= set(choices[rack]):
                    raise MethodPreparationError('HAM_TIP_LOAD_INVALID', f'Invalid positions for {rack}')
                positions.extend(f'{rack}/{p}' for p in selected)
                identities[rack] = load['request_id'] if load else 'initial'
            self.tip_positions, self.tip_load_ids = positions, identities
            self.tip_load_id = sha256(json.dumps(identities, sort_keys=True).encode()).hexdigest()
            return
        load=loads.get(self.tip_resource)
        positions=list(load['positions']) if load else list(self.configuration['execution']['tips']['available_positions'])
        if len(positions) != len(set(positions)) or not set(positions)<=set(choices[self.tip_resource]):
            raise MethodPreparationError('HAM_TIP_LOAD_INVALID','Tip load positions do not match the installed source')
        self.tip_positions=positions
        self.tip_load_id=load['request_id'] if load else 'initial'
        self.tip_load_ids = {self.tip_resource: self.tip_load_id}

    def restore_consumables(self, consumption):
        if 'tip_methods' in self.configuration['execution']:
            from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
            inventory = HamiltonTipInventoryInteractor()
            inventory.remaining(self.configuration['execution'], self.tip_positions, consumption,
                                installed_resources=inventory.position_choices(self.configuration))
            self.blocked_positions = set()
            self.position_consumption = {}
            self.tip_consumption = dict(consumption)
            self.next_tip_index = sum(consumption.values())
            return
        count = consumption.get(self.tip_resource,0)
        if (set(consumption)-{self.tip_resource} or type(count) is not int
                or not 0 <= count <= len(self.tip_positions)):
            raise MethodPreparationError('HAM_DEVICE_CONSUMPTION_INVALID','Invalid confirmed tip consumption')
        self.blocked_positions = set()
        self.position_consumption = {}
        self.next_tip_index = count

    def restore_consumable_positions(self, consumption, history):
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        inventory = HamiltonTipInventoryInteractor()
        inventory.remaining(self.configuration['execution'], self.tip_positions, consumption,
                            installed_resources=inventory.position_choices(self.configuration))
        legacy, blocked = inventory.position_history(consumption, history)
        self.restore_consumables(legacy)
        self.blocked_positions = blocked
        if 'tip_methods' in self.configuration['execution']:
            self.tip_consumption = dict(consumption)
            self.position_consumption = {rack: count - legacy[rack] for rack, count in consumption.items()}
            self.next_tip_index = sum(consumption.values())

