"""Pure single-channel planning; no HSL emitter, hardware or material updates."""
from culsma_driver_hamilton.diagnostics.definitions import HamiltonDiagnosticCode
from culsma_driver_hamilton.diagnostics.reporting import HamiltonDiagnostics
from culsma_driver_hamilton.instruments.pipetting.tips.lifecycle import TipLifecycle
from culsma_driver_hamilton.instruments.pipetting.tips.selection import TipSelector

from dataclasses import replace
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from math import ulp
from culsma_driver_hamilton.operations import (
    ActionMapping,
    DeviceResourceEffect,
    DriverPlanningError,
    TransferIntent,
    TransferOperationTranslator,
    TransferPlan,
)
from culsma_driver_hamilton.instruments.pipetting.models import (
    HamiltonDeviceContext,
    HamiltonTransferPayload,
    HamiltonTransferConstraintResolution,
    HamiltonTransferStroke,
)


class HamiltonTransferTranslator(
    TransferOperationTranslator[HamiltonDeviceContext, HamiltonTransferPayload]
):
    def __init__(self, tip_selector=None, tip_lifecycle=None):
        self.tip_selector = tip_selector if tip_selector is not None else TipSelector()
        self.tip_lifecycle = tip_lifecycle if tip_lifecycle is not None else TipLifecycle()

    constraint_methods = {
        'spread': HamiltonTransferConstraintResolution('spread', 'unmet', 'dispense_at_configured_location',
            'The requested volume is delivered; no surface spreading or uniform coverage is performed.'),
        'aseptic': HamiltonTransferConstraintResolution('aseptic', 'partial', 'fresh_tip_per_stroke',
            'Fresh tips reduce carryover; this does not establish sterile conditions.'),
    }
    accepted_requirements = tuple(constraint_methods)

    @classmethod
    def supported_requirements(cls):
        return tuple(name for name, result in cls.constraint_methods.items() if result.fulfilled)

    def resolve_constraints(self, intent):
        if (intent.constraint_options or intent.environment_requirements
                or any(value not in self.constraint_methods for value in intent.requirements)):
            raise DriverPlanningError('DRV_HAM_SEMANTICS_UNSUPPORTED',
                'No execution policy is defined for these transfer conditions', intent)
        return tuple(self.constraint_methods[name] for name in dict.fromkeys(intent.requirements))

    def resolved_volume(self, value, quantum, intent):
        """Recover device-grid values within four binary-float ULPs only.

        The language supplies resolved floats. This corrects representation noise
        such as 7.32 + 65.88, without rounding genuinely off-grid requests.
        The correction is also bounded to one billionth of a device quantum.
        Language material quantities and the caller's intent remain unchanged.
        """
        volume = Decimal(str(value))
        if not volume.is_finite() or volume <= 0:
            raise DriverPlanningError('DRV_HAM_VOLUME_UNSUPPORTED', 'Volume must be positive and finite', intent)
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
        if any(v <= 0 or v > maximum for v in volumes):
            raise DriverPlanningError(
                "DRV_HAM_VOLUME_UNSUPPORTED",
                "Volume cannot be balanced within channel capacity",
                intent,
            )
        return volumes

    def prepare(
        self, intent: TransferIntent, context: HamiltonDeviceContext
    ) -> TransferPlan[HamiltonTransferPayload]:
        resolutions = self.resolve_constraints(intent)
        for resolution in resolutions:
            if not resolution.fulfilled:
                raise DriverPlanningError('DRV_HAM_SEMANTICS_UNSUPPORTED', resolution.limitation, intent)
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
        if context.tip_capabilities:
            strokes = self.configured_strokes(intent, context, bindings, same_well_mix)
            payload = HamiltonTransferPayload(context, tuple(strokes),
                tip_policy='same_well_mix' if same_well_mix else 'fresh_per_stroke',
                constraint_resolutions=resolutions)
            return TransferPlan(intent.step_id, payload,
                tuple(ActionMapping(s.action_id, s.aliquot_index) for s in strokes),
                self.tip_lifecycle.resource_effects(context, strokes), context.environment_id, intent.span)
        minimum, maximum = Decimal(str(context.min_volume_uL)), Decimal(
            str(context.max_volume_uL)
        )
        for index, aliquot in enumerate(intent.aliquots):
            if same_well_mix and aliquot.volume_uL > context.max_volume_uL:
                raise HamiltonDiagnostics.preparation_error(HamiltonDiagnosticCode.NO_METHOD,
                    'A mixing aspiration must retain its requested volume; configure a suitable tip',
                    {'volume_uL': float(aliquot.volume_uL)}, intent)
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

    def configured_strokes(self, intent, context, bindings, same_well_mix):
        """Plan against available model capabilities without altering experimental intent."""
        consumed = set(context.consumed_tip_indices)
        held = context.held_tip_index
        strokes = []
        quantum = Decimal(str(context.volume_resolution_uL)) if context.volume_resolution_uL else None
        for index, aliquot in enumerate(intent.aliquots):
            volume = self.resolved_volume(aliquot.volume_uL, quantum, intent)
            available = [t for t in context.tip_capabilities if t.index not in consumed or t.index == held]
            methods = context.tip_methods or context.tip_capabilities
            if any(t.supports(volume) for t in methods):
                amounts = [volume]
            elif same_well_mix or not available or volume <= max(t.maximum_uL for t in available):
                self.tip_selector.select(context.tip_capabilities, consumed, volume, intent, held_index=held, methods=methods)
                raise AssertionError('unreachable')
            else:
                largest = max(methods, key=lambda t: t.maximum_uL)
                amounts = self.stroke_volumes(float(volume), Decimal(str(largest.minimum_uL)),
                    Decimal(str(largest.maximum_uL)), quantum, len(available), intent)
            for amount in amounts:
                tip = self.tip_selector.select(context.tip_capabilities, consumed, amount, intent, held_index=held if same_well_mix else None, methods=methods)
                pickup = tip.index != held
                if strokes and held is not None and pickup:
                    strokes[-1] = replace(strokes[-1], eject=True)
                strokes.append(HamiltonTransferStroke(f'{intent.step_id}:stroke:{len(strokes)}', index,
                    bindings[aliquot.source], bindings[intent.target], float(amount), tip.index,
                    pickup=pickup, eject=not same_well_mix, liquid_class=tip.liquid_class))
                consumed.add(tip.index)
                held = tip.index if same_well_mix else None
        if strokes:
            strokes[-1] = replace(strokes[-1], eject=True)
        return strokes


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
    if context.tip_capabilities:
        used = set(context.consumed_tip_indices)
        for stroke in plan.payload.strokes:
            if type(stroke.tip_index) is not int or not 0 <= stroke.tip_index < context.tip_capacity:
                raise ValueError('Stroke refers to an invalid tip identity')
            if stroke.pickup:
                if stroke.tip_index in used:
                    raise ValueError('A consumed tip cannot be picked as fresh stock')
                used.add(stroke.tip_index)
            elif stroke.tip_index not in used:
                raise ValueError('A reused tip must already have been picked')
    expected = TipLifecycle().resource_effects(context, plan.payload.strokes)
    if plan.resource_effects != expected:
        raise ValueError("plan tip effects do not match its strokes")
    return replace(
        context, next_tip_index=context.next_tip_index + consumed,
        consumed_tip_indices=(context.consumed_tip_indices + tuple(s.tip_index for s in plan.payload.strokes if s.pickup)
                              if context.tip_capabilities else ()), held_tip_index=None,
    )


def prepare_sequence(translator, transfers, context, profile, predecessors, aspiration, liquid_methods):
    """Freeze chosen tip identities; reuse only a compatible attached tip."""
    plans, indices = [], {}
    current = context
    for intent in transfers:
        prior_index = indices.get(predecessors.get(intent.step_id))
        prior = plans[prior_index] if prior_index is not None else None
        held = prior.payload.strokes[-1].tip_index if prior is not None else None
        stock = replace(current, held_tip_index=held)
        plan = translator.prepare(intent, stock)
        plan = replace(plan, payload=replace(plan.payload, planning_context=current))
        if not plan.payload.strokes[0].pickup:
            previous = prior.payload.strokes[-1]
            prior = replace(prior, payload=replace(prior.payload,
                strokes=(*prior.payload.strokes[:-1], replace(previous, eject=False)),
                tip_policy='same_well_mix' if previous.source == previous.target else 'dispense_then_mix'))
            plans[prior_index] = prior
        if liquid_methods is not None:
            plan = liquid_methods.bind(plan, intent, profile)
        if aspiration is not None:
            plan = aspiration.bind(plan, intent, profile)
        current = advance_context(current, plan)
        indices[intent.step_id] = len(plans)
        plans.append(plan)
    return tuple(plans), current

# Compatibility re-export; production calls the owning class directly.
from .tips.selection import select_tip, tip_resource_effects
