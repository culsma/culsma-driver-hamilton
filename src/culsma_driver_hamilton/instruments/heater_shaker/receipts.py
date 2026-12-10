"""Heater/shaker and tube-vortex processing evidence."""
from ...processing_models import PreparedHamiltonHeaterShaker


class HeaterShakerActionReceipt:
    def receipt_values(self, prepared, outcome, evidence):
        if not isinstance(prepared, PreparedHamiltonHeaterShaker):
            return {}
        return {'processing': {**prepared.report_values(), 'execution': outcome}}
