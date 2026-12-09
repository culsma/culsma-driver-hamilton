"""Compare complete generated phase schedules in one declared unit.

Full-call estimates include motion, vertical travel, pumping and settling. They
are station estimates, never simulator wall time or hardware measurements. A
missing estimate falls back for the *whole comparison*, not just that action.
"""
from dataclasses import dataclass
from math import isfinite, floor
from culsma_driver_hamilton.models import MethodPreparationError


@dataclass(frozen=True)
class PipettingTiming:
    profile_id: str
    calls: dict
    head_change_seconds: float

    @classmethod
    def from_settings(cls, settings):
        if settings is None:
            return None
        if (not isinstance(settings, dict) or set(settings) != {'profile_id', 'call_seconds', 'head_change_seconds'}
                or not isinstance(settings['profile_id'], str) or not settings['profile_id'].strip()
                or not isinstance(settings['call_seconds'], dict)):
            raise MethodPreparationError('HAM_TIMING_INVALID', 'Expected a named full-call estimate table')
        for head, values in settings['call_seconds'].items():
            if head not in ('channels', 'head96') or not isinstance(values, dict):
                raise MethodPreparationError('HAM_TIMING_INVALID', 'Unknown head or invalid call estimates')
            for kind, value in values.items():
                if kind not in ('tip_pickup', 'tip_return', 'aspirate', 'dispense', 'tip_eject'):
                    raise MethodPreparationError('HAM_TIMING_INVALID', 'Unknown native phase')
                if isinstance(value, dict):
                    if (kind not in ('aspirate', 'dispense') or set(value) != {'overhead_seconds', 'flow_uL_s'}):
                        raise MethodPreparationError('HAM_TIMING_INVALID', 'A liquid estimate needs overhead and flow')
                    cls.validate_seconds(value['overhead_seconds'])
                    cls.validate_seconds(value['flow_uL_s'])
                    if value['flow_uL_s'] == 0:
                        raise MethodPreparationError('HAM_TIMING_INVALID', 'Liquid flow must be positive')
                else:
                    cls.validate_seconds(value)
        cls.validate_seconds(settings['head_change_seconds'])
        return cls(settings['profile_id'], settings['call_seconds'], settings['head_change_seconds'])

    @staticmethod
    def validate_seconds(value):
        if type(value) not in (int, float) or not isfinite(value) or value < 0:
            raise MethodPreparationError('HAM_TIMING_INVALID', 'Seconds must be finite and non-negative')

    def phase_seconds(self, phase):
        kind = phase.members[0][1].native_action
        if phase.purpose == 'tip_staging' and kind == 'tip_eject':
            kind = 'tip_return'
        estimate = self.calls.get('head96' if phase.head96 else 'channels', {}).get(kind)
        if not isinstance(estimate, dict):
            return estimate
        # All active channels move simultaneously. Sum phases, not lane times.
        # The declared overhead includes XY/Z travel, acceleration, settling and
        # liquid-class air-gap delays; do not add them a second time.
        pumping = []
        for _, action in phase.members:
            params = {p.name: p.value for p in action.arguments}
            amount = action.stroke.volume_uL + 2 * params.get('mixCycles', 0) * params.get('mixVolume', 0)
            pumping.append(amount / estimate['flow_uL_s'])
        return estimate['overhead_seconds'] + max(pumping, default=0)

    def covers(self, phases):
        return all(self.phase_seconds(phase) is not None for phase in phases)


def repeated_cycle_break_even(setup8, setup96, cycle8, cycle96):
    """First positive repeat count making 96 strictly faster, or None.

With a slower 96 cycle it can win immediately, then lose later. Return 1 in
that case; callers compare actual totals rather than treating it as a threshold.
"""
    for value in (setup8, setup96, cycle8, cycle96):
        PipettingTiming.validate_seconds(value)
    if setup96 + cycle96 < setup8 + cycle8:
        return 1
    if cycle8 <= cycle96:
        return None
    return max(1, floor((setup96 - setup8) / (cycle8 - cycle96)) + 1)


def schedule_cost(phases, previous_head, timing, fallback_switch):
    """Include every staging phase and both head transitions in a chosen path."""
    cost, switches, head = 0.0, 0, previous_head
    for phase in phases:
        if phase.head96 != head:
            cost += timing.head_change_seconds if timing else fallback_switch
            switches += 1
        cost += timing.phase_seconds(phase) if timing else 1
        head = phase.head96
    return cost, switches, head
