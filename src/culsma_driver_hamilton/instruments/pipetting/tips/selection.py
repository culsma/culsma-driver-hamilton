"""Choose a model before allocating stock; no configuration, preview or device IO."""
from .lifecycle import TipLifecycle
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.operations import DriverPlanningError, DeviceResourceEffect




class TipSelector:
    """Select an exact tip model and explain its volume recommendations without consuming stock."""

    def select(self, capabilities, consumed, volume, intent=None, *, held_index=None, methods=()):
        """Match a model first, then locate stock; stock cannot change the chosen model."""
        eligible = [method for method in (methods or capabilities) if method.supports(volume)]
        chosen = min(eligible, key=lambda tip: (tip.capacity_uL, tip.model)) if eligible else None
        available = [tip for tip in capabilities
                     if chosen is not None and tip.model == chosen.model
                     and (tip.index not in consumed or tip.index == held_index)]
        if not available:
            code = 'DRV_HAM_TIP_MODEL_UNAVAILABLE' if chosen else 'DRV_HAM_TIP_CAPABILITY_UNAVAILABLE'
            message = (f'Required tip model {chosen.model} has no available stock for one {volume:g} uL aspiration'
                       if chosen else f'No configured tip/method can perform one {volume:g} uL aspiration')
            if intent is not None:
                raise DriverPlanningError(code, message, intent)
            raise MethodPreparationError(code, message)
        return min(available, key=lambda tip: (tip.index != held_index, tip.index))

    def warnings(self, context, strokes):
        """Report below-recommendation requests without changing volume or permission."""
        from dataclasses import asdict
        result = []
        for stroke in strokes:
            tip = context.tip_capabilities[stroke.tip_index] if context.tip_capabilities else None
            minimum = tip.minimum_uL if tip is not None else context.min_volume_uL
            if stroke.volume_uL >= minimum:
                continue
            result.append(dict(code='HAM_VOLUME_BELOW_RECOMMENDED_MINIMUM', severity='warning',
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

