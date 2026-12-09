"""Resolve an ordered tip pool to distinct installed native addresses."""
from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonTipInventoryInteractor:
    def resources(self, execution):
        """Publish rack-scoped stock for configured selection, retaining legacy pools."""
        tips = execution['tips']
        if 'tip_methods' not in execution:
            return {tips['labware']: list(tips['available_positions'])}
        result = {}
        for rack, position in self.addresses(tips):
            result.setdefault(rack, []).append(position)
        if tips['labware'] is not None:
            result.setdefault(tips['labware'], [])
        return result

    def remaining(self, execution, positions, consumption):
        tips = {**execution['tips'], 'available_positions': list(positions)}
        resources = self.resources({**execution, 'tips': tips})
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

    def confirmed_pickups(self, selections, outcome, evidence):
        """Use identity-bearing receipts; an aggregate count cannot identify racks."""
        planned = [row for row in selections if row['pickup']]
        if outcome == 'completed':
            return planned
        native = evidence.get('physical_receipt') or evidence.get('simulation_receipt') or evidence
        returned = {(row.get('step_id'), row.get('stroke_id'))
                    for row in native.get('pipetting', {}).get('actions', [])
                    if row.get('action') == 'tip_pickup' and row.get('main_error') == 0}
        local = {(row.get('location')) for row in evidence.get('action_results', [])
                 if row.get('kind') == 'tip_pickup' and row.get('status') == 'returned'
                 and row.get('fresh_tip', True)} if evidence.get('source') == 'local_model' else set()
        return [row for row in planned if (row['step_id'], row['action_id']) in returned
                or (row['step_id'], row['action_id'] + ':stage') in returned
                or f"{row['rack']}/{row['position']}" in local]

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
