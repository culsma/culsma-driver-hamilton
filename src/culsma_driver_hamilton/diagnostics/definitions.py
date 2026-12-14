"""The same native definitions are used by standalone tools and the OS adapter."""
from enum import StrEnum
from importlib.resources import files
import json


class HamiltonWarningCode(StrEnum):
    BELOW_RECOMMENDED_MINIMUM = 'HAM_VOLUME_BELOW_RECOMMENDED_MINIMUM'


class HamiltonDiagnosticCode(StrEnum):
    SDK_PLAN = 'DRV_HAM_SDK_PLAN_UNSUPPORTED'
    STOCK_EMPTY = 'HAM_TIPS_EXHAUSTED'
    MODEL_EMPTY = 'DRV_HAM_TIP_MODEL_UNAVAILABLE'
    NO_METHOD = 'DRV_HAM_TIP_CAPABILITY_UNAVAILABLE'
    ANALYSIS_REJECTED = 'VENUS_ANALYSIS_REJECTED'
    EXCHANGE_UNCONFIRMED = 'VENUS_EXCHANGE_UNCONFIRMED'
    DECLARATION_UNAPPLIED = 'HAM_TIP_DECLARATION_UNAPPLIED'
    LOCAL_LOAD_CONFLICT = 'HAM_LOCAL_LOAD_REQUEST_CONFLICT'
    LOCAL_LOAD_STALE = 'HAM_LOCAL_LOAD_STALE_OR_BUSY'
    LOCAL_UNMODELLED = 'HAM_LOCAL_LOAD_POSITION_UNMODELLED'
    LOCAL_POSITIONS_INVALID = 'HAM_LOCAL_LOAD_POSITIONS_INVALID'


class HamiltonDefinitions:
    @staticmethod
    def load():
        return json.loads(files(__package__).joinpath('fault_catalog.json').read_text(encoding='utf-8'))

    @staticmethod
    def document(catalog):
        definitions = {}
        for code, row in catalog.items():
            definitions[code] = dict(revision=row.get('revision', 1),
                operations=row.get('operations', ['device_prepare', 'device_execute']),
                basis=row.get('basis', 'device_receipt'),
                recovery=row.get('recovery', ['inspect_attempt']), fields=row.get('fields', {}))
        return dict(schema='culsma_diagnostic_definitions_v1',
                    namespace='culsma_driver_hamilton', definitions=definitions)
