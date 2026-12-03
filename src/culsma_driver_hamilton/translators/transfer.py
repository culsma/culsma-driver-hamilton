"""Pure single-channel planning; no HSL emitter, hardware or material updates."""

from dataclasses import replace
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from math import ulp
from ..operations import (
    ActionMapping,
    DeviceResourceEffect,
    DriverPlanningError,
    TransferIntent,
    TransferOperationTranslator,
    TransferPlan,
)
from ..transfer_models import (
    HamiltonDeviceContext,
    HamiltonTransferPayload,
    HamiltonTransferConstraintResolution,
    HamiltonTransferStroke,
)


class HamiltonTransferTranslator(
    TransferOperationTranslator[HamiltonDeviceContext, HamiltonTransferPayload]
):
    accepted_requirements = ('spread', 'aseptic')

    def resolve_constraints(self, intent):
        if (intent.constraint_options or intent.environment_requirements
                or any(value not in self.accepted_requirements for value in intent.requirements)):
            raise DriverPlanningError('DRV_HAM_SEMANTICS_UNSUPPORTED',
                'No execution policy is defined for these transfer conditions', intent)
        choices = {
            'aseptic': HamiltonTransferConstraintResolution('aseptic', 'partial', 'fresh_tip_per_stroke',
                'Fresh tips reduce carryover; this does not establish sterile conditions.'),
            'spread': HamiltonTransferConstraintResolution('spread', 'unmet', 'dispense_at_configured_location',
                'The requested volume is delivered; no surface spreading or uniform coverage is performed.'),
        }
        return tuple(choices[name] for name in dict.fromkeys(intent.requirements))

    def resolved_volume(self, value, quantum, intent):
        """Recover device-grid values within four binary-float ULPs only.

        The language supplies resolved floats. This corrects representation noise
        such as 7.32 + 65.88, without rounding genuinely off-grid requests.
        The correction is also bounded to one billionth of a device quantum.
        Language material quantities and the caller's intent remain unchanged.
        """
        volume = Decimal(str(value))
        if quantum is not None:
            nearest = (volume / quantum).to_integral_value() * quantum
            tolerance = min(Decimal.from_float(ulp(value)) * 4,
                            quantum * Decimal('1e-9'))
            if nearest <= 0 or abs(volume - nearest) > tolerance:
                raise DriverPlanningError('DRV_HAM_VOLUME_RESOLUTION_UNSUPPORTED',
                    'Volume does not match declared device resolution', intent)
            volume = nearest
        return volume

    def stroke_volumes(self, requested, minimum, maximum, quantum, stroke_budget, intent):
        volume = self.resolved_volume(requested, quantum, intent)
        if quantum is not None:
            units = volume / quantum
            max_units = int(
                (maximum / quantum).to_integral_value(rounding=ROUND_FLOOR)
            )
            if max_units < 1:
                raise DriverPlanningError(
                    "DRV_HAM_VOLUME_UNSUPPORTED",
                    "Resolution exceeds channel capacity",
                    intent,
                )
            count = (int(units) + max_units - 1) // max_units
        else:
            count = int(
                (volume / maximum).to_integral_value(rounding=ROUND_CEILING)
            )
        # Check stock before allocating a potentially large stroke sequence.
        if stroke_budget is not None and count > stroke_budget:
            raise DriverPlanningError(
                "DRV_HAM_TIPS_INSUFFICIENT",
                "Declared tip stock cannot cover fresh-per-stroke plan",
                intent,
            )
        if quantum is not None:
            base, extra = divmod(int(units), count)
            volumes = [quantum * (base + (i < extra)) for i in range(count)]
        else:
            portion = volume / count
            volumes = [portion] * (count - 1) + [volume - portion * (count - 1)]
        if any(v < minimum or v > maximum for v in volumes):
            raise DriverPlanningError(
                "DRV_HAM_VOLUME_UNSUPPORTED",
                "Volume cannot be balanced within declared channel limits",
                intent,
            )
        return volumes

    def prepare(
        self, intent: TransferIntent, context: HamiltonDeviceContext
    ) -> TransferPlan[HamiltonTransferPayload]:
        resolutions = self.resolve_constraints(intent)
        bindings = {b.reference: b.position for b in context.bindings}
        for ref in (intent.target, *(a.source for a in intent.aliquots)):
            if ref not in bindings:
                raise DriverPlanningError(
                    "DRV_HAM_BINDING_MISSING",
                    f"No physical binding for resolved identity {ref.container_id}",
                    intent,
                )
        for aliquot in intent.aliquots:
            if aliquot.source == intent.target and intent.self_transfer_policy != 'pipette_mix':
                raise DriverPlanningError(
                    "DRV_HAM_SELF_TRANSFER_UNSUPPORTED",
                    "Self-transfer requires an explicit physical semantics policy",
                    intent,
                )
        strokes = []
        same_well_mix = (intent.self_transfer_policy == 'pipette_mix'
                         and all(a.source == intent.target for a in intent.aliquots))
        minimum, maximum = Decimal(str(context.min_volume_uL)), Decimal(
            str(context.max_volume_uL)
        )
        for index, aliquot in enumerate(intent.aliquots):
            quantum = (
                Decimal(str(context.volume_resolution_uL))
                if context.volume_resolution_uL is not None
                else None
            )
            volumes = self.stroke_volumes(aliquot.volume_uL, minimum, maximum, quantum,
                                          (None if same_well_mix and context.tip_capacity > context.next_tip_index
                                           else context.tip_capacity - context.next_tip_index - len(strokes)), intent)
            for amount in volumes:
                stroke_index = len(strokes)
                strokes.append(
                    HamiltonTransferStroke(
                        f"{intent.step_id}:stroke:{stroke_index}",
                        index,
                        bindings[aliquot.source],
                        bindings[intent.target],
                        float(amount),
                        context.next_tip_index + stroke_index,
                    )
                )
        if same_well_mix:
            strokes = [replace(stroke,tip_index=context.next_tip_index,pickup=i==0,eject=i==len(strokes)-1)
                       for i,stroke in enumerate(strokes)]
        payload = HamiltonTransferPayload(context, tuple(strokes),
            tip_policy='same_well_mix' if same_well_mix else 'fresh_per_stroke', constraint_resolutions=resolutions)
        return TransferPlan(
            intent.step_id,
            payload,
            tuple(ActionMapping(s.action_id, s.aliquot_index) for s in strokes),
            (DeviceResourceEffect(context.tip_resource_id, sum(s.pickup for s in strokes)),),
            context.environment_id,
            intent.span,
        )


def advance_context(
    context: HamiltonDeviceContext, plan: TransferPlan[HamiltonTransferPayload]
) -> HamiltonDeviceContext:
    """Apply device planning effects only; caller retains ownership of old/new state."""
    if (
        context != plan.payload.planning_context
        or plan.environment_id != context.environment_id
    ):
        raise ValueError("plan does not match the current device planning snapshot")
    consumed = sum(stroke.pickup for stroke in plan.payload.strokes)
    expected = (
        DeviceResourceEffect(context.tip_resource_id, consumed),
    )
    if plan.resource_effects != expected:
        raise ValueError("plan tip effects do not match its strokes")
    return replace(
        context, next_tip_index=context.next_tip_index + consumed
    )
