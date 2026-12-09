"""Independent checks of the physical tip identity in a declared local model."""
from decimal import Decimal, InvalidOperation
from .models import SimulationError


def load_tip_methods(value):
    if not isinstance(value, dict):
        raise SimulationError('HAM_LOCAL_TIP_METHOD_INVALID')
    result = {}
    for rack, method in value.items():
        if (not isinstance(rack, str) or not rack or '/' in rack
                or not isinstance(method, dict)
                or set(method) != {'minimum_uL','maximum_uL','capacity_uL','liquid_classes'}
                or not isinstance(method['liquid_classes'], list) or not method['liquid_classes']
                or any(not isinstance(c, str) or not c for c in method['liquid_classes'])):
            raise SimulationError('HAM_LOCAL_TIP_METHOD_INVALID')
        try:
            minimum, maximum, capacity = (Decimal(str(method[k])) for k in ('minimum_uL','maximum_uL','capacity_uL'))
            if not all(v.is_finite() for v in (minimum,maximum,capacity)) or not (minimum > 0 and 0 < maximum <= capacity):
                raise ValueError('volume bounds')
        except (InvalidOperation, ValueError):
            raise SimulationError('HAM_LOCAL_TIP_METHOD_INVALID', rack) from None
        result[rack] = dict(minimum_uL=str(minimum),maximum_uL=str(maximum),capacity_uL=str(capacity),
                            liquid_classes=tuple(method['liquid_classes']))
    return result


def validate_tip_aspiration(profile, identity, volume, held, liquid_class):
    if not profile.tip_methods:
        return
    rack = (identity or '').split('/')[0]
    method = profile.tip_methods.get(rack)
    if (method is None or not 0 < volume <= Decimal(method['maximum_uL'])
            or held + volume > Decimal(method['capacity_uL'])
            or liquid_class not in method['liquid_classes']):
        raise SimulationError('HAM_LOCAL_TIP_METHOD_MISMATCH', rack)
