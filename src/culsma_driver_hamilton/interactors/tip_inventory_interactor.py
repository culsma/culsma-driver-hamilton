"""Resolve an ordered tip pool to distinct installed native addresses."""
from ..models import MethodPreparationError


class HamiltonTipInventoryInteractor:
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
