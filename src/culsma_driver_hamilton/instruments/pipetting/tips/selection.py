"""Choose a model before allocating stock; no configuration, preview or device IO."""
from culsma_driver_hamilton.diagnostics.definitions import HamiltonDiagnosticCode, HamiltonWarningCode
from culsma_driver_hamilton.diagnostics.reporting import HamiltonDiagnostics
from dataclasses import dataclass
from .lifecycle import TipLifecycle
# Re-exported by the legacy operations.pipetting.tip_selection entry point.
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.operations import DeviceResourceEffect, DriverPlanningError


@dataclass(frozen=True)
class AvailableTipStock:
    candidates: tuple
    consumed: frozenset
    held_index: int | None

    def check_availability(self, model, volume, intent=None):
        matching = [tip for tip in self.candidates if tip.model == model
                    and (tip.index not in self.consumed or tip.index == self.held_index)]
        if not matching:
            raise HamiltonDiagnostics.preparation_error(HamiltonDiagnosticCode.MODEL_EMPTY,
                f'Required tip model {model} has no available stock for one {volume:g} uL aspiration',
                dict(model=model, requested=1, available=0), intent)
        return min(matching, key=lambda tip: (tip.index != self.held_index, tip.index))


class TipSelector:
    """Select an exact tip model and explain its volume recommendations without consuming stock."""

    def select(self, capabilities, consumed, volume, intent=None, *, held_index=None, methods=()):
        """Match a model first, then locate stock; stock cannot change the chosen model."""
        eligible = [method for method in (methods or capabilities) if method.supports(volume)]
        chosen = min(eligible, key=lambda tip: (tip.capacity_uL, tip.model)) if eligible else None
        if chosen is None:
            raise HamiltonDiagnostics.preparation_error(HamiltonDiagnosticCode.NO_METHOD,
                f'No configured tip/method can perform one {volume:g} uL aspiration',
                {'volume_uL': float(volume)}, intent)
        stock = AvailableTipStock(tuple(capabilities), frozenset(consumed), held_index)
        return stock.check_availability(chosen.model, volume, intent)

    def warnings(self, context, strokes):
        """Report below-recommendation requests without changing volume or permission."""
        from dataclasses import asdict
        result = []
        for stroke in strokes:
            tip = context.tip_capabilities[stroke.tip_index] if context.tip_capabilities else None
            minimum = tip.minimum_uL if tip is not None else context.min_volume_uL
            if stroke.volume_uL >= minimum:
                continue
            result.append(dict(code=HamiltonWarningCode.BELOW_RECOMMENDED_MINIMUM.value, severity='warning',
                action_id=stroke.action_id, aliquot_index=stroke.aliquot_index,
                requested_volume_uL=stroke.volume_uL, recommended_minimum_uL=minimum,
                tip_model=tip.model if tip is not None else None,
                tip_resource_id=tip.resource_id if tip is not None else context.tip_resource_id,
                message=(f'Requested {stroke.volume_uL:g} uL is below the recommended minimum {minimum:g} uL. '
                         'Pipetting accuracy and repeatability may be affected; execution may continue at the requested volume.'),
                evidence=([asdict(row) for row in tip.range_evidence if stroke.volume_uL < row.minimum_uL]
                          if tip is not None else [])))
        return result


# Legacy function API; internal consumers use the classes above.

def select_tip(capabilities, consumed, volume, intent=None, *, held_index=None, methods=()):
    """Compatibility entry; implementation belongs to TipSelector.select."""
    return TipSelector().select(capabilities, consumed, volume, intent, held_index=held_index, methods=methods)


def volume_range_warnings(context, strokes):
    """Compatibility entry; implementation belongs to TipSelector.warnings."""
    return TipSelector().warnings(context, strokes)


def tip_resource_effects(context, strokes):
    """Compatibility entry; planned consumption belongs to TipLifecycle."""
    return TipLifecycle().resource_effects(context, strokes)

