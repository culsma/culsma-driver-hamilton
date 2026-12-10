"""Magnet phase receipts; a failed/unknown return proves no completed phase."""
from copy import deepcopy
from ...processing_models import PreparedHamiltonMagnetic


class MagneticActionReceipt:
    def receipt_values(self, prepared, outcome, evidence):
        if not isinstance(prepared, PreparedHamiltonMagnetic):
            return {}
        phases = {}
        if outcome == 'completed':
            phases = ({'verify_removed': 'returned'} if prepared.intent.producer_step_id is not None
                      else {'dock': 'returned', 'wait': 'returned'})
        return {'module_id': prepared.report['module_id'],
                'request': deepcopy(prepared.report['request']), 'phases': phases}
