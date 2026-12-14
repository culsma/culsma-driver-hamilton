"""Compile resolved transfers as one method; no CULS parsing or device submission."""
from culsma_driver_hamilton.instruments.pipetting.tips.lifecycle import TipLifecycle

from dataclasses import replace
from hashlib import sha256
from math import isfinite
from pathlib import PurePosixPath
from collections.abc import Mapping
from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse
from culsma_driver_hamilton.operations import TransferIntent, TransferOperationTranslator
from culsma_driver_hamilton.instruments.pipetting.compilation_contracts import HamiltonActionEmission, HamiltonHslEmission, PipettingCatalog
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonCompilationResult, HamiltonHslProfile
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.models import (
    HamiltonDeviceContext,
    HamiltonTransferPayload,
    HamiltonLiquidPosition,
)
from culsma_driver_hamilton.instruments.pipetting.planning import advance_context
from culsma_driver_hamilton.interactors.layout_validation_interactor import validate_layout_bindings


def validate_dependency(artifact: MethodArtifact) -> None:
    if (
        not artifact.name
        or PurePosixPath(artifact.name).name != artifact.name
        or any(c in artifact.name for c in ("\\", '"', "\r", "\n", "\x00"))
        or artifact.name in {".", "..", "manifest.json", "transfer_generated.hsl"}
    ):
        raise MethodPreparationError(
            "HAM_PROFILE_ARTIFACT_INVALID", "Dependency requires a simple safe filename"
        )
    artifact.name.encode("ascii")
    if sha256(artifact.content).hexdigest() != artifact.sha256:
        raise MethodPreparationError("HAM_PROFILE_ARTIFACT_CHANGED", artifact.name)


def validate_profile(
    context: HamiltonDeviceContext, profile: HamiltonHslProfile
) -> None:
    profile.monitoring.validate()
    if type(profile.mix_with_dispense_tip) is not bool:
        raise MethodPreparationError("HAM_TIP_POLICY_UNSUPPORTED", "Expected boolean mix_with_dispense_tip")
    if (
        profile.environment_id != context.environment_id
        or profile.channel_id != context.channel_id
        or profile.tip_resource_id != context.tip_resource_id
    ):
        raise MethodPreparationError(
            "HAM_PROFILE_MISMATCH",
            "Profile must match environment, channel and tip resource",
        )
    if context.volume_resolution_uL is None:
        raise MethodPreparationError(
            "HAM_PROFILE_RESOLUTION_MISSING",
            "HSL requires explicit device volume resolution",
        )
    if (
        isinstance(profile.channel_index, bool)
        or not isinstance(profile.channel_index, int)
        or not 1 <= profile.channel_index <= 8
    ):
        raise MethodPreparationError(
            "HAM_PROFILE_CHANNEL_UNSUPPORTED",
            "Expected a pipetting channel index from 1 to 8",
        )
    if (
        isinstance(profile.channel_use, bool)
        or not isinstance(profile.channel_use, int)
        or profile.channel_use != 2
    ):
        raise MethodPreparationError(
            "HAM_PROFILE_MODE_UNSUPPORTED",
            "SDK channel masks use channel-pattern mode 2",
        )
    if (
        isinstance(profile.dispense_mode, bool)
        or not isinstance(profile.dispense_mode, int)
        or profile.dispense_mode not in (1, 3)
    ):
        raise MethodPreparationError(
            "HAM_PROFILE_MODE_UNSUPPORTED",
            "Fresh-tip lowering requires jet/surface empty-tip mode 1 or 3",
        )
    for height in (profile.aspiration_height_mm, profile.dispense_height_mm):
        if (
            isinstance(height, bool)
            or not isinstance(height, (int, float))
            or not isfinite(height)
            or height < 0
        ):
            raise MethodPreparationError(
                "HAM_PROFILE_HEIGHT_INVALID",
                "Fixed heights must be explicit finite nonnegative values",
            )
    if (
        not isinstance(profile.tip_positions, tuple)
        or not all(isinstance(p, HamiltonLiquidPosition) for p in profile.tip_positions)
        or len(profile.tip_positions) != context.tip_capacity
        or len(set(profile.tip_positions)) != len(profile.tip_positions)
    ):
        raise MethodPreparationError(
            "HAM_PROFILE_TIPS_INVALID",
            "Provide one distinct physical location per declared fresh tip",
        )
    if not isinstance(profile.waste_position, HamiltonLiquidPosition):
        raise MethodPreparationError(
            "HAM_PROFILE_WASTE_INVALID", "Explicit physical waste location required"
        )
    liquids = {b.position for b in context.bindings}
    if (
        set(profile.tip_positions) & liquids
        or profile.waste_position in liquids
        or profile.waste_position in profile.tip_positions
    ):
        raise MethodPreparationError(
            "HAM_PROFILE_LOCATION_CONFLICT",
            "Liquid, fresh-tip and waste positions must be distinct",
        )
    validate_dependency(profile.layout)
    if not profile.layout.name.endswith(".lay"):
        raise MethodPreparationError(
            "HAM_PROFILE_LAYOUT_INVALID", "A layout file is required"
        )
    if not isinstance(profile.resources, tuple):
        raise MethodPreparationError(
            "HAM_PROFILE_ARTIFACT_INVALID", "Resources must be an immutable tuple"
        )
    for artifact in profile.resources:
        validate_dependency(artifact)
        if not artifact.name.endswith(".res"):
            raise MethodPreparationError(
                "HAM_PROFILE_ARTIFACT_INVALID",
                "Only layout resource files are accepted",
            )
    names = [profile.layout.name, *(r.name for r in profile.resources)]
    if len(names) != len(set(names)):
        raise MethodPreparationError(
            "HAM_PROFILE_ARTIFACT_INVALID", "Duplicate dependency names"
        )

    validate_layout_bindings(context, profile)


class HamiltonTransferCompiler:
    def __init__(
        self,
        translator: TransferOperationTranslator[
            HamiltonDeviceContext, HamiltonTransferPayload
        ],
        emitter: HamiltonActionEmission,
        catalog: PipettingCatalog,
    ):
        self.translator, self.emitter, self.catalog = translator, emitter, catalog

    def compile(
        self,
        transfers: tuple[TransferIntent, ...],
        context: HamiltonDeviceContext,
        profile: HamiltonHslProfile,
        traverses: Mapping[str, PipetteTraverse] | None = None,
        *, operation_order: tuple[str, ...] | None = None, aspiration=None, liquid_methods=None,
    ) -> HamiltonCompilationResult:
        validate_profile(context, profile)
        if (
            not isinstance(transfers, tuple)
            or not transfers
            or not all(isinstance(t, TransferIntent) for t in transfers)
        ):
            raise MethodPreparationError(
                "HAM_TRANSFER_INPUT_INVALID",
                "A nonempty tuple of resolved transfers is required",
            )
        if len({t.step_id for t in transfers}) != len(transfers):
            raise MethodPreparationError(
                "HAM_TRANSFER_ID_CONFLICT", "Step identities must be unique"
            )
        if aspiration is not None:
            aspiration = aspiration.for_modules(self.emitter.action_modules)
        plans = []
        current = context
        ids = tuple(t.step_id for t in transfers)
        order = ids if operation_order is None else operation_order
        transfer_ids = set(ids)
        if tuple(step for step in order if step in transfer_ids) != ids:
            raise MethodPreparationError('HAM_BATCH_INPUT_INVALID', 'Transfer order differs from batch order')
        continuing = TipLifecycle().find_mix_continuations(transfers, order, context.max_volume_uL, traverses or {}, profile.mix_with_dispense_tip)
        predecessors={step:ids[i-1] for i,step in enumerate(ids) if i and step in continuing}
        if profile.channel_batches:
            from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
            predecessors=HamiltonMultichannel().mix_tip_predecessors(transfers,order,profile,traverses or {})
            # Cross-statement reuse applies only to single-stroke pairs.
            by_id={t.step_id:t for t in transfers}
            predecessors={step:prior for step,prior in predecessors.items()
                          if by_id[step].aliquots[0].volume_uL<=context.max_volume_uL
                          and by_id[prior].aliquots[0].volume_uL<=context.max_volume_uL}
        successors=set(predecessors.values())
        if context.tip_capabilities:
            plans, current = self.configured_plans(transfers, context, profile, predecessors,
                                                   aspiration, liquid_methods)
            return self.emitter.emit(plans, profile, self.catalog.load(), current,
                                     **({'traverses': traverses} if traverses is not None else {}))
        planned={}
        for index, intent in enumerate(transfers):
            prior=planned.get(predecessors.get(intent.step_id))
            use_attached=prior is not None
            keep_attached=intent.step_id in successors
            tip_index=prior.payload.strokes[-1].tip_index if prior else current.next_tip_index
            stock=replace(current,next_tip_index=tip_index) if prior else current
            plan=self.translator.prepare(intent,stock)
            if use_attached or keep_attached:
                stroke, = plan.payload.strokes
                stroke=replace(stroke,pickup=not use_attached,eject=not keep_attached)
                effect, = plan.resource_effects
                plan=replace(plan,payload=replace(plan.payload,strokes=(stroke,),planning_context=current,
                    tip_policy='same_well_mix' if stroke.source==stroke.target else 'dispense_then_mix'),
                    resource_effects=(replace(effect,consumed=int(stroke.pickup)),))
            planned[intent.step_id]=plan
            if liquid_methods is not None:
                plan = liquid_methods.bind(plan, intent, profile)
            if aspiration is not None:
                plan = aspiration.bind(plan, intent, profile)
            current = advance_context(current, plan)
            plans.append(plan)
        if traverses is not None:
            return self.emitter.emit(tuple(plans), profile, self.catalog.load(), current, traverses)
        return self.emitter.emit(tuple(plans), profile, self.catalog.load(), current)

    def configured_plans(self, transfers, context, profile, predecessors, aspiration, liquid_methods):
        from .planning import prepare_sequence
        return prepare_sequence(self.translator, transfers, context, profile, predecessors, aspiration, liquid_methods)

# Preserve names re-exported by the pre-existing public modules.
from culsma_driver_hamilton.instruments.pipetting.tips.lifecycle import shared_mix_continuations
from culsma_driver_hamilton.instruments.pipetting.tips.lifecycle import validate_tip_lifecycle
