"""Resolve an ordered tip pool to distinct installed native addresses."""
from culsma_driver_hamilton.models import MethodPreparationError
from .models import TipAction


class HamiltonTipInventoryInteractor:
    def position_choices(self, configuration):
        """Installed rack addresses, independent of the initial or current stock."""
        stock = self.resources(configuration['execution'])
        if 'layout' not in configuration:
            return stock
        from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
        layout = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
        if 'tip_methods' in configuration['execution']:
            for rack, placement in layout.items():
                if placement['model'] in configuration['execution']['tip_methods']:
                    stock.setdefault(rack, [])
        return {rack: list(HamiltonDeviceLayoutInteractor.positions(layout[rack]['model']))
                for rack in stock}

    def initial_stock(self, configuration):
        """Installed sources include configured empty racks, without inventing stock."""
        stock = self.resources(configuration['execution'])
        return {rack: stock.get(rack, []) for rack in self.position_choices(configuration)}

    def preparation_settings(self, execution, candidates=None):
        """Return an independent, resolved configuration for method preparation.

        candidates, when supplied by live tip state, have already been filtered.
        Raw configurations are resolved here once; consumers never clear filters.
        """
        from copy import deepcopy
        settings = deepcopy(execution)
        tips = settings['tips']
        if candidates is None:
            if 'selection_positions' in tips and 'tip_methods' not in settings:
                raise MethodPreparationError('HAM_TIP_METHOD_MISSING',
                                             'Position selection requires identity-bearing tip methods')
            candidates = self.selected(tips, tips['available_positions'])
        tips['available_positions'] = list(candidates)
        tips.pop('selection_positions', None)
        return settings

    def selected(self, tips, remaining, *, updated_racks=()):
        """Initial filters apply until an operator replaces that rack's stock."""
        if 'selection_positions' not in tips:
            return list(remaining)
        selected = self.addresses({**tips, 'available_positions': tips['selection_positions']})
        if not set(selected) <= set(self.addresses(tips)):
            raise MethodPreparationError('HAM_TIP_SELECTION_INVALID', 'Selected positions must belong to the installed tip pool')
        allowed = {f'{rack}/{position}' for rack, position in selected}
        return [value for value in remaining
                if (value.split('/')[0] if '/' in value else tips['labware']) in updated_racks
                or (value if '/' in value else f"{tips['labware']}/{value}") in allowed]

    def position_history(self, consumption, history):
        """Resolve the current load from newest receipts, keeping count-only history conservative."""
        pending = dict(consumption)
        blocked, identified = set(), {}
        for record in reversed(history):
            for rack, count in record['consumption'].items():
                take = min(pending.get(rack, 0), count)
                positions = record.get('positions', {}).get(rack, [])
                # A partially overlapping historical record has no reliable position split.
                if take and take == count and len(positions) == count:
                    blocked.update(f'{rack}/{position}' for position in positions)
                    identified[rack] = identified.get(rack, 0) + count
                pending[rack] = max(0, pending.get(rack, 0) - take)
        return {rack: count - identified.get(rack, 0) for rack, count in consumption.items()}, blocked

    def pickup_positions(self, selections):
        result = {}
        for row in selections:
            if row['pickup']:
                result.setdefault(row['rack'], []).append(row['position'])
        return result

    def resources(self, execution):
        """Publish rack-scoped stock for configured selection, retaining legacy pools."""
        tips = execution['tips']
        if 'tip_methods' not in execution:
            # Removing the last single-rack source leaves no inventory identity.
            if tips['labware'] is None and not tips['available_positions']:
                return {}
            return {tips['labware']: list(tips['available_positions'])}
        result = {}
        for rack, position in self.addresses(tips):
            result.setdefault(rack, []).append(position)
        if tips['labware'] is not None:
            result.setdefault(tips['labware'], [])
        return result

    def remaining(self, execution, positions, consumption, *, installed_resources=()):
        tips = {**execution['tips'], 'available_positions': list(positions)}
        resources = self.resources({**execution, 'tips': tips})
        # A declared empty rack remains an installed resource with zero stock.
        for rack in self.resources(execution):
            resources.setdefault(rack, [])
        for rack in installed_resources:
            resources.setdefault(rack, [])
        if set(consumption) - resources.keys() or any(type(n) is not int or not 0 <= n <= len(resources[r])
                                                    for r, n in consumption.items()):
            raise MethodPreparationError('HAM_DEVICE_CONSUMPTION_INVALID', 'Invalid per-rack tip consumption')
        if 'tip_methods' not in execution:
            return list(positions)[consumption.get(tips['labware'], 0):]
        used = {rack: 0 for rack in resources}
        remaining = []
        for rack, position in self.addresses(tips):
            used[rack] += 1
            if used[rack] > consumption.get(rack, 0):
                remaining.append(f'{rack}/{position}')
        return remaining

    @staticmethod
    def confirmed_actions(evidence, action: TipAction):
        """Keep native identities and local locations distinct at the receipt boundary."""
        native = evidence.get('physical_receipt') or evidence.get('simulation_receipt') or evidence
        monitoring = native.get('pipetting', {})
        if monitoring.get('status') == 'invalid':
            return (), set()
        rows = tuple(row for row in monitoring.get('actions', ())
                     if row.get('action') == action and type(row.get('main_error')) is int
                     and row['main_error'] == 0)
        local = set()
        if evidence.get('source') == 'local_model':
            for row in evidence.get('action_results', ()):
                if row.get('kind') != action or row.get('status') != 'returned':
                    continue
                confirmed = (row.get('fresh_tip', True) if action is TipAction.PICKUP
                             else row.get('returned_to_origin'))
                if confirmed is True:
                    local.add(row.get('location'))
        return rows, local

    def confirmed_pickups(self, selections, outcome, evidence):
        """Use identity-bearing receipts; an aggregate count cannot identify racks."""
        planned = [row for row in selections if row['pickup']]
        if outcome == 'completed':
            return planned
        rows, local = self.confirmed_actions(evidence, TipAction.PICKUP)
        returned = {(row.get('step_id'), row.get('stroke_id')) for row in rows}
        return [row for row in planned if (row['step_id'], row['action_id']) in returned
                or (row['step_id'], row['action_id'] + ':stage') in returned
                or f"{row['rack']}/{row['position']}" in local]

    def confirmed_returns(self, selections, pickups, evidence):
        # The last stroke of a continuous mix owns the eject, the first owns the pickup.
        rows, local = self.confirmed_actions(evidence, TipAction.EJECT)
        ejected = {(a.get('step_id'), a.get('stroke_id'), a.get('labware'), a.get('position')) for a in rows}
        returned = {}
        for row in selections:
            rack, position = row['rack'], row['position']
            if (row['eject'] and position in pickups.get(rack, ())
                    and ((row['step_id'], row['action_id'], rack, position) in ejected or f'{rack}/{position}' in local)):
                returned.setdefault(rack, []).append(position)
        return returned

    def validate_planned_pickups(self, planned, prepared_supports):
        """A planned pickup must exist in the support's declared physical load."""
        for rack, position in planned:
            if rack in prepared_supports and position not in prepared_supports[rack]:
                raise MethodPreparationError('HAM_TIP_LOAD_CONFLICT',
                    f'Planned tip {rack}/{position} is absent from the declared tip support')

    def addresses(self, tips):
        primary = tips.get('labware')
        available = tips.get('available_positions')
        if not isinstance(available, list):
            raise MethodPreparationError('HAM_BUNDLE_TIPS_INVALID', 'Ordered tip positions required')
        result = []
        for value in available:
            if not isinstance(value, str) or not value or value.count('/') > 1:
                raise MethodPreparationError('HAM_BUNDLE_TIPS_INVALID', 'Invalid tip address')
            rack, position = value.split('/') if '/' in value else (primary, value)
            if not isinstance(rack, str) or not rack or not position or any(c.isspace() for c in rack+position):
                raise MethodPreparationError('HAM_BUNDLE_TIPS_INVALID', 'Invalid tip address')
            result.append((rack, position))
        if len(set(result)) != len(result):
            raise MethodPreparationError('HAM_BUNDLE_TIPS_INVALID', 'Tip addresses must be distinct')
        return tuple(result)
