"""Select a method before aspiration. No device IO or estimated volume from capacity."""
from dataclasses import dataclass
from decimal import Decimal
from enum import IntEnum
from math import isfinite, ulp

from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry, grid_height, number
from .emptying import EmptyingMethods


# OS material snapshots allow eight binary floating-point steps at depletion.
MATERIAL_BOUNDARY_ULPS = 8


class NativeAspirateMode(IntEnum):
    """VENUS SDK models.enums.AspirateMode, revision 842145551fbe."""
    NORMAL = 0
    ASPIRATE_ALL = 2


@dataclass(frozen=True)
class Decision:
    mode: str
    height_mm: Decimal
    immersion_mm: Decimal
    touch: bool
    above_touch_mm: Decimal
    evidence: str
    geometric_residual_uL: Decimal | None = None
    emptying_basis: str | None = None
    follow_to_bottom: bool = False

    @property
    def uses_following(self):
        return self.mode == 'capacitive' or self.follow_to_bottom

    def emptying_report(self):
        if self.mode == 'aspirate_all' and self.uses_following:
            return {'emptying': {'positioning': 'liquid_following', 'basis': self.emptying_basis,
                                 'volume_measured': False}}
        if self.geometric_residual_uL is None:
            return {}
        return {'emptying': {
            'positioning': 'touch_off' if self.touch else 'fixed',
            'lift_mm': float(self.above_touch_mm) if self.touch else None,
            'geometric_residual_uL': float(self.geometric_residual_uL),
            'basis': self.emptying_basis, 'volume_measured': False,
        }}

    def arguments(self):
        lld = int(self.uses_following)
        native_mode = NativeAspirateMode.ASPIRATE_ALL if self.mode == 'aspirate_all' else NativeAspirateMode.NORMAL
        values = {'aspirateMode': int(native_mode), 'capacitiveLLD': lld, 'pressureLLD': 0, 'liquidFollowing': lld,
                  'submergeDepth': float(self.immersion_mm), 'liquidHeight': float(self.height_mm),
                  'touchOff': int(self.touch), 'aspPosAboveTouch': float(self.above_touch_mm)}
        return {key: (value, 'number', self.evidence) for key, value in values.items()}


@dataclass(frozen=True)
class MethodAssessment:
    decision: Decision | None
    automatic_reason: str
    fixed_reason: str


def remaining_after_aspiration(before: Decimal, amount: Decimal) -> Decimal:
    """Reconcile OS float inventory with a planned stroke only at the depletion boundary."""
    stock, draw = float(before), float(amount)
    if (0 < stock and isfinite(stock) and 0 < draw and isfinite(draw)
            and abs(stock - draw) <= MATERIAL_BOUNDARY_ULPS * max(ulp(stock), ulp(draw))):
        return Decimal(0)
    return before - amount


class StrokeSelection:
    """Compilation-local projected inventory. Step snapshots override prior projections."""
    def __init__(self, profiles, material_by_step, supports=None, *, action_modules=None):
        self.profiles = profiles
        self.snapshots = material_by_step
        self.supports = supports or {}
        self.volumes = {}
        self.action_modules = action_modules

    def for_modules(self, action_modules):
        """Create fresh projected state with the owning pipeline's module collection."""
        return StrokeSelection(self.profiles, self.snapshots, self.supports, action_modules=action_modules)

    def bind(self, plan, intent, profile):
        from dataclasses import replace
        # Legacy direct method preparation has no OS inventory contract.
        if not self.snapshots:
            return plan
        snapshot = self.snapshots.get(intent.step_id)
        if snapshot is not None:
            self.volumes = {key: None if value is None else number(value) for key, value in snapshot.items()}
        strokes = []
        for stroke in plan.payload.strokes:
            source = intent.aliquots[stroke.aliquot_index].source.container_id
            target = intent.target.container_id
            amount = number(stroke.volume_uL)
            before = self.volumes.get(source)
            pos = stroke.source
            context = plan.payload.planning_context
            tip = profile.tip_positions[stroke.tip_index]
            support = self.supports.get((intent.step_id, pos.labware_id), 'home')
            from ..action_modules import StrokeAspirationContext
            decision = (self.action_modules.select_aspiration(
                StrokeAspirationContext(plan, stroke, profile, self.profiles, before, support))
                if self.action_modules is not None else None)
            if decision is None:
                decision = self.profiles.select(pos.labware_id, pos.position, tip.labware_id, context.channel_id,
                                                (stroke.liquid_class or context.liquid_class), support, before, amount)
            strokes.append(replace(stroke, aspiration=decision))
            if before is not None:
                self.volumes[source] = remaining_after_aspiration(before, amount)
            if self.volumes.get(target) is not None:
                self.volumes[target] += amount
        return replace(plan, payload=replace(plan.payload, strokes=tuple(strokes)))


def material_snapshot(expected_material):
    return {item.reference.container_id: item.volume_uL if getattr(item, 'physical_volume_known', True) else None
            for item in expected_material}


def batch_selection(profiles, operations, mounted):
    snapshots, supports = {}, {}
    for op, on_support in zip(operations, mounted, strict=True):
        step = op.intent.step_id
        expected = getattr(op, 'expected_material', ())
        if expected:
            snapshots[step] = material_snapshot(expected)
        for binding in op.bindings:
            supports[step, binding.labware] = profiles.support_for(binding.labware, on_support)
    return StrokeSelection(profiles, snapshots, supports)


class AspirationMethodSelector:
    """Assess automatic, detected-source and fixed-height aspiration under the same rules."""

    def bounds(self, geometry, limits, mode):
        """Resolve mode-specific policy without changing installed container geometry."""
        policy = dict(limits)
        policy.update(limits.get(mode) or {})
        low = max(number(policy['bottom_gap_mm']), geometry.native_floor) + number(policy['z_error_mm'])
        high = min(geometry.wall[-1][0], number(policy['max_height_mm'])) - number(policy['z_error_mm'])
        return policy, low, high

    def lowest_grid_height(self, geometry, low, grid, error, gap):
        """Find the first grid position that fits the complete inserted tip."""
        lo, hi = 0, int(geometry.wall[-1][0] / grid)
        while lo < hi:
            mid = (lo + hi) // 2
            z = grid * mid
            if z >= low and geometry.fits(z - error, gap):
                hi = mid
            else:
                lo = mid + 1
        z = lo * grid
        if z < low or not geometry.fits(z - error, gap):
            return None
        return z

    def assess_automatic(self, geometry, limits, before_min, before_max, remaining, evidence, *, emptying=False):
        if not limits.get('capacitive'):
            return None, 'automatic detection unavailable for these profiles'
        policy, low, high = self.bounds(geometry, limits, 'capacitive')
        depth = number(policy['follow_depth_mm'])
        error, gap, grid = (number(policy[k]) for k in ('z_error_mm', 'side_gap_mm', 'grid_mm'))
        immersion = number(policy['min_immersion_mm'])
        if not 0 < geometry.inlet + depth <= 10 or depth < immersion + error:
            return None, 'automatic immersion outside configured method bounds'
        z = self.lowest_grid_height(geometry, low, grid, error, gap)
        if z is None:
            return None, 'tip does not fit the container at an automatic grid position'
        required = z + geometry.inlet + depth
        max_surface = min(geometry.wall[-1][0], high + geometry.inlet + depth)
        # Normal draws need immersion through the last microlitre. The SDK's
        # Aspirate All follows a receding surface and only needs initial immersion.
        available = before_min if emptying else remaining
        if (required > geometry.wall[-1][0] or max_surface < 0
                or available < geometry.volume_at(required)
                or before_max > geometry.volume_at(max_surface)):
            surface = 'starting' if emptying else 'terminal'
            return None, f'automatic following requires {surface} surface >= {required} mm'
        if (before_min < number(policy.get('min_detect_ul', 0))
                or before_max > number(policy.get('max_detect_ul', geometry.volume_at(geometry.wall[-1][0])))):
            return None, 'starting volume outside configured detection range'
        if emptying:
            return Decision('aspirate_all', Decimal(0), geometry.inlet + depth, False, Decimal(0), evidence,
                            emptying_basis='Hamilton Aspirate All with capacitive liquid following',
                            follow_to_bottom=True), 'feasible'
        return Decision('capacitive', Decimal(0), geometry.inlet + depth, False, Decimal(0), evidence), 'feasible'

    def assess_detected_source(self, geometry, limits, evidence, amount=None):
        """Use live LLD for external stock; a protocol load is not its fill level.

        A zero-volume SDK detection precedes selection using the same profile rules
        as a known inventory. Detection failure is never a blind fixed-height retry.
        """
        if not limits.get('capacitive'):
            return MethodAssessment(None, 'live detection unavailable for these profiles',
                                    'physical source volume is not known')
        if amount is None:
            raise ValueError('A live-source decision requires the requested stroke volume')
        from culsma_driver_hamilton.instruments.pipetting.aspiration.detected import DetectedSourceDecision, compile_volume_bands
        bands = compile_volume_bands(geometry, limits, amount, evidence)
        return MethodAssessment(DetectedSourceDecision(geometry, bands, evidence) if bands else None,
                                'measure source before selecting automatic or fixed height',
                                'selected from measured surface and existing profiles')

    def assess_fixed(self, geometry, limits, remaining, evidence, *, empty_from=None):
        """Check entry immersion for emptying, or terminal immersion for a normal draw."""
        if 'fixed' not in limits:
            return None, 'fixed-height method unavailable'
        policy, low, high = self.bounds(geometry, limits, 'fixed')
        method = limits.get('emptying') if empty_from is not None else None
        policy = EmptyingMethods.fixed_policy(policy, method)
        error, gap, grid = (number(policy[k]) for k in ('z_error_mm', 'side_gap_mm', 'grid_mm'))
        immersion = number(policy['min_immersion_mm'])
        contact = policy.get('contact_height_mm')
        if contact is not None:
            contact = number(contact)
            if not geometry.fits(contact, Decimal(0)):
                return None, 'configured contact position does not fit the tip'
            low = max(low, contact)
        cover = geometry.inlet + immersion + error
        available = remaining if empty_from is None else empty_from
        if empty_from is not None:
            z = self.lowest_grid_height(geometry, low, grid, error, gap)
        else:
            z = grid_height(geometry, available, cover, low, high, grid, strict=immersion == 0)
        if 'height_mm' in policy:
            z = number(policy['height_mm'])
        if (z is None or z < low or z > high or z % grid
                or z + cover > geometry.wall[-1][0]
                or geometry.volume_at(z + cover) > available
                or not geometry.fits(z - error, gap)):
            volume_label = 'remaining' if empty_from is None else 'starting'
            return None, (f'fixed-height interval empty or requested height outside it; '
                          f'installed floor={geometry.native_floor} mm, planned floor={low} mm, '
                          f'immersion={immersion} mm, z error={error} mm, {volume_label}={available} uL')
        # Even a zero immersion policy requires the opening to be below the surface.
        if geometry.volume_at(z + geometry.inlet + error) >= available:
            surface = 'terminal' if empty_from is None else 'starting'
            return None, f'fixed-height opening is not below the {surface} liquid surface'
        lift = z - contact if contact is not None else Decimal(0)
        if empty_from is None:
            return Decision('fixed', z, Decimal(0), contact is not None, lift, evidence), 'feasible'
        residual = geometry.volume_at(z + geometry.inlet)
        reason = EmptyingMethods.check_position(limits, z, contact, grid, residual)
        if reason:
            return None, reason
        basis = method['basis'] if method else 'profile geometry only'
        return Decision('aspirate_all', z, Decimal(0), contact is not None, lift, evidence,
                        residual, basis), 'feasible'

    def assess(self, geometry: Geometry, limits, before, amount, evidence):
        before, amount = number(before), number(amount)
        source_error = number(limits.get('source_volume_error_ul', 0))
        draw_error = number(limits.get('draw_error_ul', 0))
        before_min, before_max = before - source_error, before + source_error
        nominal_remaining = remaining_after_aspiration(before, amount)
        remaining = nominal_remaining - source_error - draw_error
        if not amount or not ('fixed' in limits or 'capacitive' in limits):
            raise ValueError("Invalid aspiration method bounds")
        for mode in ('capacitive', 'fixed'):
            if mode in limits:
                policy, low, high = self.bounds(geometry, limits, mode)
                if number(policy['grid_mm']) <= 0 or high < low:
                    raise ValueError("Invalid aspiration method bounds")
        emptying = nominal_remaining == 0
        if before_min < 0 or (remaining < 0 and not emptying) or before_max > geometry.volume_at(geometry.wall[-1][0]):
            return MethodAssessment(None, 'volume outside container inventory', 'volume outside container inventory')
        # Never replace a calibrated endpoint, contact method or a required
        # positive geometric floor with a controller-managed descent.
        if emptying and not self.allows_native_emptying(geometry, limits):
            automatic_reason = 'preserve configured emptying geometry'
        else:
            native, automatic_reason = self.assess_automatic(
                geometry, limits, before_min, before_max, remaining, evidence, emptying=emptying)
            if native is not None:
                return MethodAssessment(native, automatic_reason, 'not needed')
        fixed, fixed_reason = self.assess_fixed(
            geometry, limits, remaining, evidence, empty_from=before_min if emptying else None)
        return MethodAssessment(fixed, automatic_reason, fixed_reason)

    def allows_native_emptying(self, geometry, limits):
        # Only replace an unqualified fixed-zero endpoint. Unaffected profiles
        # and calibrated methods retain their original depletion behavior.
        if not limits.get('emptying_clearance_required') or limits.get('emptying'):
            return False
        if not limits.get('capacitive') or 'fixed' not in limits:
            return False
        policy, low, _ = self.bounds(geometry, limits, 'fixed')
        return (low == 0 and 'height_mm' not in policy and 'contact_height_mm' not in policy
                and geometry.fits(Decimal(0), number(policy['side_gap_mm'])))

    def select(self, geometry: Geometry, limits, before, amount, evidence):
        """Resolve the method once from the source inventory and installed profiles."""
        return self.assess(geometry, limits, before, amount, evidence).decision


# Legacy function API; internal consumers use the classes above.

def method_bounds(geometry, limits, mode):
    """Compatibility entry; implementation belongs to AspirationMethodSelector.bounds."""
    return AspirationMethodSelector().bounds(geometry, limits, mode)


def lowest_grid_height(geometry, low, grid, error, gap):
    """Compatibility entry; implementation belongs to AspirationMethodSelector.lowest_grid_height."""
    return AspirationMethodSelector().lowest_grid_height(geometry, low, grid, error, gap)


def assess_automatic(geometry, limits, before_min, before_max, remaining, evidence):
    """Compatibility entry; implementation belongs to AspirationMethodSelector.assess_automatic."""
    return AspirationMethodSelector().assess_automatic(geometry, limits, before_min, before_max, remaining, evidence)


def assess_detected_source(geometry, limits, evidence, amount=None):
    """Compatibility entry; implementation belongs to AspirationMethodSelector.assess_detected_source."""
    return AspirationMethodSelector().assess_detected_source(geometry, limits, evidence, amount)


def assess_fixed(geometry, limits, remaining, evidence, *, empty_from=None):
    """Compatibility entry; implementation belongs to AspirationMethodSelector.assess_fixed."""
    return AspirationMethodSelector().assess_fixed(geometry, limits, remaining, evidence, empty_from=empty_from)


def assess_methods(geometry: Geometry, limits, before, amount, evidence):
    """Compatibility entry; implementation belongs to AspirationMethodSelector.assess."""
    return AspirationMethodSelector().assess(geometry, limits, before, amount, evidence)


def select_method(geometry: Geometry, limits, before, amount, evidence):
    """Compatibility entry; implementation belongs to AspirationMethodSelector.select."""
    return AspirationMethodSelector().select(geometry, limits, before, amount, evidence)
