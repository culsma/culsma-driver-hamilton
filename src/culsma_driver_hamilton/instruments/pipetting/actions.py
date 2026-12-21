"""Named device arguments and statement-local Transfer action expansion."""
from .tips.models import TipDisposal

from decimal import Decimal
from math import isfinite
import re
from culsma_driver_hamilton.operations import TransferPlan
from culsma_driver_hamilton.instruments.pipetting.compilation_models import (
    HamiltonCallArgument,
    HamiltonDeviceAction,
    HamiltonHslProfile,
    HamiltonTransferFragment,
    HamiltonSequenceBinding,
    HamiltonVolumeArray,
)
from culsma_driver_hamilton.instruments.pipetting.compiler import validate_profile
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonTransferPayload
from culsma_driver_hamilton.instruments.pipetting.planning import advance_context


def hsl_string(value: str) -> str:
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) > 126 for c in value):
        raise MethodPreparationError(
            "HAM_HSL_STRING_INVALID", "HSL strings require printable ASCII"
        )
    # VENUS's lexer has a bounded literal buffer. Build long values from short
    # literals without shortening the runtime policy or changing its numbers.
    # 250 characters is a serialization chunk size, not a limit on the value.
    chunks = [value[i:i + 250] for i in range(0, len(value), 250)] or ['']
    return ' + '.join('"' + part.replace("\\", "\\\\").replace('"', '\\"') + '"'
                      for part in chunks)


def hsl_number(value: float) -> str:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    ):
        raise MethodPreparationError(
            "HAM_HSL_NUMBER_INVALID", "HSL numbers must be finite"
        )
    return format(Decimal(str(value)), "f")


class HamiltonActionSerializationInteractor:
    def execute(
        self, action: HamiltonDeviceAction, parameter_names: tuple[str, ...]
    ) -> str:
        """Match by parameter name, then serialize in the pinned signature order."""
        arguments = {a.name: a for a in action.arguments}
        if (
            len(arguments) != len(action.arguments)
            or len(set(parameter_names)) != len(parameter_names)
            or set(arguments) != set(parameter_names)
        ):
            raise MethodPreparationError(
                "HAM_OEM_SIGNATURE_INVALID", action.function_name + " named parameters"
            )
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", action.function_name):
            raise MethodPreparationError(
                "HAM_HSL_REFERENCE_INVALID", "Invalid function identifier"
            )
        values = []
        for name in parameter_names:
            argument = arguments[name]
            if not argument.origin:
                raise MethodPreparationError("HAM_PARAMETER_ORIGIN_MISSING", name)
            if argument.kind == "string":
                value = hsl_string(argument.value)
            elif argument.kind == "number":
                value = hsl_number(argument.value)
            elif argument.kind == "reference":
                if not isinstance(argument.value, str) or not re.fullmatch(
                    r"[A-Za-z_][A-Za-z0-9_]*", argument.value
                ):
                    raise MethodPreparationError("HAM_HSL_REFERENCE_INVALID", name)
                value = argument.value
            else:
                raise MethodPreparationError("HAM_PARAMETER_KIND_INVALID", name)
            values.append(value)
        return (
            "stepResults = CulsmaPipetting::"
            + action.function_name
            + "("
            + ", ".join(values)
            + ");"
        )


class HamiltonTransferFragmentInteractor:
    def execute(
        self,
        plan: TransferPlan[HamiltonTransferPayload],
        profile: HamiltonHslProfile,
        first_stroke_index: int = 0,
    ) -> HamiltonTransferFragment:
        """Lower exactly one statement; method lifecycle belongs to the caller."""
        context = plan.payload.planning_context
        validate_profile(context, profile)
        if profile.pipette_traverse is not None:
            profile.pipette_traverse.validate_vantage_channel(profile.channel_index)
        advance_context(context, plan)
        if (
            isinstance(first_stroke_index, bool)
            or not isinstance(first_stroke_index, int)
            or first_stroke_index < 0
        ):
            raise MethodPreparationError(
                "HAM_FRAGMENT_INDEX_INVALID",
                "Nonnegative namespace allocation required",
            )
        if plan.payload.tip_policy not in ("fresh_per_stroke", "same_well_mix", "dispense_then_mix"):
            raise MethodPreparationError(
                "HAM_TIP_POLICY_UNSUPPORTED",
                "Unknown Hamilton tip policy",
            )
        pattern = (
            "0" * (profile.channel_index - 1) + "1" + "0" * (8 - profile.channel_index)
        )
        actions, sequences, volume_arrays = [], [], []
        for index, stroke in enumerate(plan.payload.strokes, first_stroke_index):
            quantum = Decimal(str(context.volume_resolution_uL))
            units = Decimal(str(stroke.volume_uL)) / quantum
            if units != units.to_integral_value():
                raise MethodPreparationError(
                    "HAM_HSL_VOLUME_INVALID", "Stroke violates device volume resolution"
                )
            returning = profile.tip_disposal is TipDisposal.RETURN_TO_ORIGIN
            destination = profile.tip_positions[stroke.tip_index] if returning else profile.waste_position
            origin_field = 'profile.tip_positions[stroke.tip_index]' if returning else 'profile.waste_position'
            for label, position, origin in (
                ("source", stroke.source, "stroke.source"),
                ("target", stroke.target, "stroke.target"),
                (
                    "tip",
                    profile.tip_positions[stroke.tip_index],
                    "profile.tip_positions[stroke.tip_index]",
                ),
                ("waste", destination, origin_field),
            ):
                sequences.append(
                    HamiltonSequenceBinding(f"{label}{index}", index, position, origin)
                )
            volume_arrays.append(
                HamiltonVolumeArray(
                    f"volumes{index}",
                    index,
                    tuple(
                        stroke.volume_uL if channel == profile.channel_index else 0
                        for channel in range(1, 17)
                    ),
                )
            )
            # Names follow the pinned reference signature; values follow the chosen profile/policy.
            common = {
                "ML_STAR": ("ML_STAR", "reference", "method.device"),
                "channelVariable": (
                    pattern,
                    "string",
                    "profile.channel_index:8-bit-pattern",
                ),
                "sequenceCounting": (
                    0,
                    "number",
                    f"{plan.payload.tip_policy}:single-position:no-sequence-counting",
                ),
                "channelUse": (profile.channel_use, "number", "profile.channel_use"),
            }
            liquid = {
                **common,
                "volumeArray": (
                    f"volumes{index}",
                    "reference",
                    "stroke.volume_uL:16-element-array",
                ),
                "liquidClass": (stroke.liquid_class or context.liquid_class, "string", stroke.liquid_method_basis or "context.liquid_class"),
                "capacitiveLLD": (
                    0,
                    "number",
                    "fixed_height_policy:disabled:pending-vendor-validation",
                ),
                "liquidFollowing": (
                    0,
                    "number",
                    "fixed_height_policy:disabled:pending-vendor-validation",
                ),
                "mixCycles": (0, "number", f"{plan.payload.tip_policy}:no-mixing"),
                "touchOff": (0, "number", "fixed_height_policy:no-touch-off"),
                "submergeDepth": (
                    0,
                    "number",
                    "fixed_height_policy:reference-zero:pending-vendor-validation",
                ),
                "mixPosition": (0, "number", "no-mixing:reference-zero"),
                "mixVolume": (0, "number", "no-mixing:reference-zero"),
                "airTransportRetractDist": (
                    0,
                    "number",
                    "reference-zero:pending-vendor-validation",
                ),
            }
            definitions = (
                (
                    "tip_pickup",
                    "Channel_TipPickUp_001",
                    {
                        **common,
                        "tipSequence": (
                            f"tip{index}",
                            "reference",
                            "profile.tip_positions[stroke.tip_index]",
                        ),
                    },
                ),
                (
                    "aspirate",
                    "Channel_Aspirate_002",
                    {
                        **liquid,
                        "capacitiveLLD": (int(profile.monitoring.liquid_level.value == "capacitive"), "number", "profile.monitoring.liquid_level"),
                        "liquidFollowing": (int(profile.monitoring.liquid_level.value == "capacitive"), "number", "profile.monitoring.liquid_level"),
                        "submergeDepth": (profile.monitoring.submerge_depth_mm, "number", "profile.monitoring.submerge_depth_mm"),
                        "aspirateSequence": (
                            f"source{index}",
                            "reference",
                            "stroke.source",
                        ),
                        "aspirateMode": (
                            0,
                            "number",
                            "reference-mode-zero:pending-vendor-validation",
                        ),
                        "pressureLLD": (
                            0,
                            "number",
                            "fixed_height_policy:disabled:pending-vendor-validation",
                        ),
                        "liquidHeight": (
                            profile.aspiration_height_mm,
                            "number",
                            "profile.aspiration_height_mm",
                        ),
                        "maxLLdDifference": (0, "number", "no-LLD:reference-zero"),
                        "aspPosAboveTouch": (
                            0,
                            "number",
                            "no-touch-off:reference-zero",
                        ),
                    },
                ),
                (
                    "dispense",
                    "Channel_Dispense_002",
                    {
                        **liquid,
                        "dispenseSequence": (
                            f"target{index}",
                            "reference",
                            "stroke.target",
                        ),
                        "dispenseMode": (
                            profile.dispense_mode,
                            "number",
                            "profile.dispense_mode",
                        ),
                        "zMoveAfterStep": (
                            0,
                            "number",
                            "reference-zero:pending-vendor-validation",
                        ),
                        "sideTouch": (0, "number", "fixed_height_policy:no-side-touch"),
                        "liquidHeight": (
                            profile.dispense_height_mm,
                            "number",
                            "profile.dispense_height_mm",
                        ),
                        "dispPositionAboveTouch": (
                            0,
                            "number",
                            "no-touch-off:reference-zero",
                        ),
                    },
                ),
                (
                    "tip_eject",
                    "Channel_TipOrNeedleEject_001",
                    {
                        **common,
                        "wasteSequence": (
                            f"waste{index}",
                            "reference",
                            origin_field,
                        ),
                        "useDefaultWaste": (
                            0,
                            "number",
                            "profile:return-to-origin" if returning else "profile:explicit-waste-sequence",
                        ),
                    },
                ),
            )
            for action, function, parameters in definitions:
                if action not in stroke.native_actions():
                    continue
                if action == 'aspirate' and stroke.aspiration is not None:
                    parameters.update(stroke.aspiration.arguments())
                    if stroke.aspiration.mode == 'detected':
                        function = 'Channel_AdaptiveAspirate'
                arguments = tuple(
                    HamiltonCallArgument(name, *data)
                    for name, data in parameters.items()
                )
                actions.append(
                    HamiltonDeviceAction(action, function, stroke, index, arguments, profile.channel_index)
                )
        return HamiltonTransferFragment(
            plan,
            tuple(actions),
            tuple(dict.fromkeys(a.function_name for a in actions)),
            tuple(sequences),
            tuple(volume_arrays),
            profile.pipette_traverse,
        )
