"""Driver-local diagnostic snapshots. Never import an OS, or grant retry authority."""
from .definitions import HamiltonDefinitions


class HamiltonDiagnostics:
    @staticmethod
    def document(code, facts, *, operation, phase, execution_state, request_id=None):
        definitions = HamiltonDefinitions.document(HamiltonDefinitions.load())
        row = definitions['definitions'][code]
        fields = row['fields']
        required = {key for key, kind in fields.items() if not kind.startswith('optional_')}
        issues = []
        if operation not in row['operations']:
            issues.append('operation_mismatch')
        if not required <= set(facts) <= set(fields):
            issues.append('fields_mismatch')
        for field in fields.keys() & facts.keys():
            types = {'str': (str,), 'bool': (bool,), 'int': (int,), 'number': (int, float), 'optional_int': (int,)}
            if type(facts[field]) not in types[fields[field]]:
                issues.append('invalid_' + field)
        return dict(schema='culsma_diagnostic_v1', namespace=definitions['namespace'],
                    owner=definitions['namespace'], code=code.value, **row, facts={} if issues else dict(facts),
                    context=dict(operation=operation, phase=phase, execution_state=execution_state,
                                 request_id=request_id), cause_type=None, reporting_issues=issues)

    @classmethod
    def preparation_error(cls, code, message, facts, intent=None):
        from ..models import MethodPreparationError
        from ..operations import DriverPlanningError
        error = (MethodPreparationError(code.value, message) if intent is None
                 else DriverPlanningError(code.value, message, intent))
        try:
            error.diagnostics = (cls.document(code, facts, operation='device_prepare',
                phase='prepare', execution_state='not_started', request_id=getattr(intent, 'step_id', None)),)
        except Exception:
            error.reporting_issues = ('diagnostic_conversion_failed',)
        return error

    @classmethod
    def load_rejection(cls, code, request_id, resource, *, conditions=None):
        result = dict(request_id=request_id, status='rejected', error=code.value)
        try:
            result['diagnostics'] = [cls.document(code, dict(resource_id=resource, **(conditions or {})),
                operation='state_update',
                phase='validate', execution_state='not_started', request_id=request_id)]
        except Exception:
            result['reporting_issues'] = ['diagnostic_conversion_failed']
        return result
