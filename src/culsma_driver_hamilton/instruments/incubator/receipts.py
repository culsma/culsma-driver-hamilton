"""Incubator processing evidence, shared by plate and tube entry points."""
from ...processing_models import PreparedHamiltonIncubation


class IncubationActionReceipt:
    def receipt_values(self, prepared, outcome, evidence):
        if not isinstance(prepared, PreparedHamiltonIncubation):
            return {}
        return {'processing': {**prepared.report_values(), 'execution': outcome}}
