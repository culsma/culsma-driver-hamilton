"""Interpret liquid evidence for the common operation receipt."""
from .monitoring import liquid_verification


class PipettingActionReceipt:
    def receipt_values(self, prepared, outcome, evidence):
        # An absent liquid observation remains unverified, including processing-only runs.
        return {'liquid_verification': liquid_verification(evidence)}
