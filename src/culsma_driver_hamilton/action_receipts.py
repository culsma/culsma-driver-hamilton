"""Collect instrument-owned receipt fields without interpreting device semantics."""
from typing import Protocol
from copy import deepcopy
import json
from .action_results import PreparedOperation


class ActionReceiptSource(Protocol):
    def receipt_values(self, prepared: PreparedOperation, outcome: str, evidence: dict) -> dict: ...


class ActionReceiptModules:
    # These fields belong to execution, never to an instrument's interpretation.
    reserved_fields = frozenset({'backend', 'preparation_report', 'reporting_errors',
        'attempt_id', 'operation_kind', 'consumable_positions', 'returned_tip_positions', 'constraint_resolutions',
        'member_step_ids', 'feedback_scope', 'requests', 'mounted_placement'})

    def __init__(self, modules):
        self.modules = tuple(modules)

    @classmethod
    def standard(cls):
        from .instruments.pipetting.receipts import PipettingActionReceipt
        from .instruments.magnet.receipts import MagneticActionReceipt
        from .instruments.heater_shaker.receipts import HeaterShakerActionReceipt
        from .instruments.incubator.receipts import IncubationActionReceipt
        return cls((PipettingActionReceipt(), MagneticActionReceipt(),
                    HeaterShakerActionReceipt(), IncubationActionReceipt()))

    def receipt_values(self, prepared, outcome, evidence, *, occupied_fields=()):
        """Isolate each formatter; failures must not erase a hardware outcome."""
        values, errors = {}, []
        reserved = self.reserved_fields | set(occupied_fields)
        for index, module in enumerate(self.modules):
            owner = f'{type(module).__module__}.{type(module).__qualname__}'
            try:
                contribution = module.receipt_values(deepcopy(prepared), outcome, deepcopy(evidence))
                if not isinstance(contribution, dict) or any(type(key) is not str for key in contribution):
                    raise TypeError('Receipt fields must be a string-keyed dictionary')
                conflicts = contribution.keys() & (reserved | values.keys())
                if conflicts:
                    errors.append({'module': owner, 'index': index, 'code': 'receipt_field_conflict',
                                   'fields': sorted(conflicts)})
                    continue
                # Catch unserializable output here, before it can break OS result persistence.
                json.dumps(contribution, allow_nan=False)
                values.update(deepcopy(contribution))
            except Exception as error:
                errors.append({'module': owner, 'index': index, 'code': 'receipt_format_failed',
                               'error_type': type(error).__name__})
        if errors:
            values['reporting_errors'] = errors
        return values

    def enrich(self, prepared, result):
        """Retain outcome, resources and raw evidence even when reporting fails."""
        payload = result['payload']
        errors = []
        try:
            report = deepcopy(prepared).report_values()
            json.dumps(report, allow_nan=False)
            payload['preparation_report'] = report
        except Exception as error:
            errors.append({'code': 'preparation_report_failed', 'error_type': type(error).__name__})
        fields = self.receipt_values(prepared, result['outcome'], payload['backend'],
                                     occupied_fields=payload.keys())
        errors.extend(fields.pop('reporting_errors', ()))
        payload.update(fields)
        if errors:
            payload.setdefault('reporting_errors', []).extend(errors)
        return result
