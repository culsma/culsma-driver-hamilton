"""Tip reuse eligibility and complete per-channel lifecycle validation."""
from culsma_driver_hamilton.operations import DeviceResourceEffect
from culsma_driver_hamilton.models import MethodPreparationError


class TipLifecycle:
    """Decide planned tip reuse and validate the pickup-to-disposal sequence."""

    def find_mix_continuations(self, transfers, operation_order, maximum, traverses, mix_with_dispense_tip=False):
        """Find adjacent single-stroke mixes in the same container with matching traverse requirements."""
        by_step = {intent.step_id: intent for intent in transfers}
        previous = None
        continuations = set()
        for step in operation_order:
            intent = by_step.get(step)
            if (intent is None or intent.self_transfer_policy not in (None, 'pipette_mix')
                    or intent.requirements or intent.constraint_options or intent.environment_requirements
                    or len(intent.aliquots) != 1
                    or intent.aliquots[0].volume_uL > maximum):
                previous = None
                continue
            is_mix = intent.self_transfer_policy == 'pipette_mix' and intent.aliquots[0].source == intent.target
            if (is_mix and previous is not None and previous.target == intent.target
                    and traverses.get(previous.step_id) == traverses.get(step)):
                continuations.add(step)
            is_fill = intent.self_transfer_policy is None and intent.aliquots[0].source != intent.target
            previous = intent if is_mix or (mix_with_dispense_tip and is_fill) else None
        return continuations

    def validate_plan(self, plans, profile=None):
        held = {}
        picked = set()
        assignments = {m["step_id"]: m["channel"] for batch in profile.channel_batches for m in batch} if profile else {}
        for plan in plans:
            cursor = plan.payload.planning_context.next_tip_index
            channel = assignments.get(plan.step_id, 1)
            for stroke in plan.payload.strokes:
                same_well = stroke.source == stroke.target
                shared = not stroke.pickup or not stroke.eject
                fill_then_mix = (plan.payload.tip_policy == 'dispense_then_mix' and not same_well
                                 and stroke.pickup and not stroke.eject and len(plan.payload.strokes) == 1)
                if shared and not (fill_then_mix or (same_well and plan.payload.tip_policy == 'same_well_mix')):
                    raise MethodPreparationError('HAM_TIP_POLICY_UNSUPPORTED', 'Shared tips require same-well mixing')
                if stroke.pickup:
                    configured = bool(plan.payload.planning_context.tip_capabilities)
                    if channel in held or stroke.tip_index in picked or (not configured and stroke.tip_index != cursor):
                        raise MethodPreparationError('HAM_PLANNING_STATE_INVALID', 'Unexpected tip pickup')
                    picked.add(stroke.tip_index)
                    cursor += 1
                elif held.get(channel) != (stroke.tip_index, stroke.source):
                    raise MethodPreparationError('HAM_PLANNING_STATE_INVALID', 'Mix tip or well changed')
                if stroke.eject:
                    held.pop(channel, None)
                else:
                    held[channel] = (stroke.tip_index, stroke.target)
        if held:
            raise MethodPreparationError('HAM_PLANNING_STATE_INVALID', 'Mix tip still attached at method end')

    def resource_effects(self, context, strokes):
        if not context.tip_capabilities:
            return (DeviceResourceEffect(context.tip_resource_id, sum(s.pickup for s in strokes)),)
        counts = {}
        for stroke in strokes:
            if stroke.pickup:
                rack = context.tip_capabilities[stroke.tip_index].resource_id
                counts[rack] = counts.get(rack, 0) + 1
        return tuple(DeviceResourceEffect(rack, count) for rack, count in counts.items())


# Legacy function API; internal consumers use the classes above.

def shared_mix_continuations(transfers, operation_order, maximum, traverses, mix_with_dispense_tip=False):
    """Compatibility entry; implementation belongs to TipLifecycle.find_mix_continuations."""
    return TipLifecycle().find_mix_continuations(transfers, operation_order, maximum, traverses, mix_with_dispense_tip)


def validate_tip_lifecycle(plans, profile=None):
    """Compatibility entry; implementation belongs to TipLifecycle.validate_plan."""
    return TipLifecycle().validate_plan(plans, profile)
