"""Container-local dimensions in mm; volumes in µL. Profiles supply decimal strings."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR


def number(raw):
    value = Decimal(str(raw))
    if not value.is_finite() or value < 0:
        raise ValueError("Expected a finite nonnegative dimension")
    return value


@dataclass(frozen=True)
class Geometry:
    # Each segment ends at h; incremental volume is a*x + b*x² + c*x³
    # where x is measured from that segment's start.
    segments: tuple
    wall: tuple
    tip: tuple
    native_floor: Decimal
    inlet: Decimal

    @classmethod
    def from_records(cls, container, tip):
        segments = tuple(tuple(map(number, row)) for row in container['volume_segments'])
        wall, outline = (tuple(tuple(map(number, row)) for row in points)
                         for points in (container['inner_radius_mm'], tip['outer_radius_mm']))
        for points in (wall, outline):
            if (len(points) < 2 or any(len(p) != 2 for p in points) or points[0][0] != 0
                    or any(a[0] >= b[0] for a, b in zip(points, points[1:]))):
                raise ValueError("Invalid piecewise linear outline")
        if any(a[1] > b[1] for a, b in zip(wall, wall[1:])):
            raise ValueError("Only upward-widening wells are supported")
        last = 0
        for end, a, b, c in segments:
            if end <= last or not (a or b or c):
                raise ValueError("Invalid volume segment")
            last = end
        if last != wall[-1][0]:
            raise ValueError("Volume curve and outline must cover the same depth")
        return cls(segments, wall, outline, number(container['native_floor_mm']), number(tip['inlet_top_mm']))

    def volume_at(self, height):
        if not 0 <= height <= self.wall[-1][0]:
            raise ValueError("Height outside container profile")
        start = total = Decimal(0)
        for end, a, b, c in self.segments:
            x = min(end, height) - start
            total += x * (a + x * (b + x*c))
            if height <= end:
                break
            start = end
        return total

    def fits(self, z, gap):
        length = self.wall[-1][0] - z
        if z < self.native_floor or not 0 <= length <= self.tip[-1][0]:
            return False
        # The difference of two linear outlines takes its minimum at a knot.
        knots = {Decimal(0), length}
        knots.update(s for s, _ in self.tip if s <= length)
        knots.update(h - z for h, _ in self.wall if h >= z)
        return all(radius_at(self.tip, s) + gap <= radius_at(self.wall, z+s) for s in knots)


def radius_at(points, h):
    for (lo, a), (hi, b) in zip(points, points[1:]):
        if lo <= h <= hi:
            return a + (b-a)*(h-lo)/(hi-lo)
    raise ValueError("Height outside outline")


def grid_height(geometry, remaining, cover, floor, ceiling, grid, *, strict=False):
    """Highest grid point with sufficient liquid; binary search the monotone curve."""
    lo = int((floor/grid).to_integral_value(rounding=ROUND_CEILING))
    hi = int((min(ceiling, geometry.wall[-1][0]-cover)/grid).to_integral_value(rounding=ROUND_FLOOR))
    best = None
    while lo <= hi:
        mid = (lo+hi)//2
        z = grid*mid
        required = geometry.volume_at(z + cover)
        if required < remaining or (required == remaining and not strict):
            best, lo = z, mid+1
        else:
            hi = mid-1
    return best
