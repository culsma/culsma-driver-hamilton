"""Compile the existing profile selector for a source measured at execution time.

The table contains intervals in measured source volume, not tube identities or
task-specific fill amounts. Both point boundaries and open intervals are kept:
an opening exactly at the final surface is different from one below it.
"""
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import AspirationMethodSelector
from dataclasses import dataclass
from decimal import Decimal

from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import number
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import Decision


@dataclass(frozen=True)
class VolumeBand:
    lower: Decimal
    upper: Decimal
    include_lower: bool
    include_upper: bool
    decision: Decision

    def contains(self, volume):
        return (self.lower < volume or self.include_lower and self.lower == volume) and (
            volume < self.upper or self.include_upper and self.upper == volume)


def decision_boundaries(geometry, limits, amount):
    """Find every volume at which the ordinary selector can change its answer."""
    amount = number(amount)
    source_error = number(limits.get('source_volume_error_ul', 0))
    draw_error = number(limits.get('draw_error_ul', 0))
    capacity = geometry.volume_at(geometry.wall[-1][0])
    points = {Decimal(0), capacity, amount, source_error, capacity - source_error}
    for mode in ('capacitive', 'fixed'):
        if mode not in limits:
            continue
        policy, low, high = AspirationMethodSelector().bounds(geometry, limits, mode)
        grid, error = number(policy['grid_mm']), number(policy['z_error_mm'])
        if grid <= 0 or high < low:
            raise ValueError('Invalid aspiration method bounds')
        if mode == 'capacitive':
            depth = geometry.inlet + number(policy['follow_depth_mm'])
            z = AspirationMethodSelector().lowest_grid_height(geometry, low, grid, error, number(policy['side_gap_mm']))
            if z is not None and z + depth <= geometry.wall[-1][0]:
                points.add(amount + source_error + draw_error + geometry.volume_at(z + depth))
            points.add(geometry.volume_at(min(geometry.wall[-1][0], high + depth)) - source_error)
            points.add(number(policy.get('min_detect_ul', 0)) + source_error)
            points.add(number(policy.get('max_detect_ul', capacity)) - source_error)
        else:
            immersion = number(policy['min_immersion_mm'])
            heights = ([number(policy['height_mm'])] if 'height_mm' in policy else
                       [grid * index for index in range(int(geometry.wall[-1][0] / grid) + 1)])
            for z in heights:
                for cover in (geometry.inlet + immersion + error, geometry.inlet + error):
                    if 0 <= z + cover <= geometry.wall[-1][0]:
                        points.add(amount + source_error + draw_error + geometry.volume_at(z + cover))
    return tuple(sorted(p for p in points if 0 <= p <= capacity))


def compile_volume_bands(geometry, limits, amount, evidence):
    """Reuse assess_methods at each interval; no second aspiration policy."""
    boundaries = decision_boundaries(geometry, limits, amount)
    bands = []
    for index, lower in enumerate(boundaries):
        spans = [(lower, lower, True, True)]
        if index + 1 < len(boundaries):
            spans.append((lower, boundaries[index + 1], False, False))
        for lo, hi, include_lo, include_hi in spans:
            decision = AspirationMethodSelector().assess(geometry, limits, (lo + hi) / 2, amount, evidence).decision
            if decision is None:
                continue
            band = VolumeBand(lo, hi, include_lo, include_hi, decision)
            if (bands and bands[-1].decision == decision and bands[-1].upper == lo
                    and (bands[-1].include_upper or include_lo)):
                prior = bands.pop()
                band = VolumeBand(prior.lower, hi, prior.include_lower, include_hi, decision)
            bands.append(band)
    return tuple(bands)


@dataclass(frozen=True)
class DetectedSourceDecision:
    geometry: object
    bands: tuple[VolumeBand, ...]
    evidence: str
    mode: str = 'detected'

    def select_height(self, height):
        volume = self.geometry.volume_at(number(height))
        return next((band.decision for band in self.bands if band.contains(volume)), None)

    def encode(self):
        values = [len(self.geometry.segments)]
        for segment in self.geometry.segments:
            values.extend(segment)
        values.append(len(self.bands))
        for band in self.bands:
            d = band.decision
            # Internal flags only. VENUS receives its own mode (0 or 2) and
            # independent LLD/follow flags, exactly as with a known source.
            flags = (2 if d.mode == 'aspirate_all' else 0) | int(d.uses_following)
            values.extend((band.lower, band.upper, int(band.include_lower), int(band.include_upper),
                           flags,
                           d.height_mm, d.immersion_mm, int(d.touch), d.above_touch_mm))
        return ','.join(format(v, 'f') for v in values) + ','

    def arguments(self):
        # Actual scalar values are selected after the zero-volume detection call.
        args = Decision('fixed', Decimal(0), Decimal(0), False, Decimal(0), self.evidence).arguments()
        args['livePolicy'] = (self.encode(), 'string', self.evidence)
        return args

# Compatibility re-export; production calls the owning class directly.
from .selection import assess_methods, method_bounds, lowest_grid_height
