"""Emit SDK pipetting calls as unvalidated HSL source; never execute the result."""
from .lowering import HamiltonActionLowering

from hashlib import sha256
from dataclasses import replace
from collections.abc import Mapping
from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse
import re
import zlib
from culsma_driver_hamilton.instruments.pipetting.catalog import method_includes, method_libraries
from culsma_driver_hamilton.operations import TransferPlan
from culsma_driver_hamilton.instruments.pipetting.compilation_models import (
    HamiltonActionSourceMapping,
    HamiltonCompilationResult,
    HamiltonHslProfile,
)
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonDeviceContext, HamiltonTransferPayload
from culsma_driver_hamilton.instruments.pipetting.actions import (
    HamiltonTransferFragmentInteractor,
    HamiltonActionSerializationInteractor,
    hsl_string,
    hsl_number,
)


def make_hsl_artifact(
    name: str,
    lines: list[str],
    *,
    author: str = "Culsma",
    generation_time: str = "2026-10-10 00:00",
) -> MethodArtifact:
    content = ("\r\n".join(lines) + "\r\n").encode("ascii")
    if (
        not isinstance(author, str)
        or not author.isascii()
        or not author.isalnum()
        or not isinstance(generation_time, str)
        or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", generation_time
        )
    ):
        raise MethodPreparationError(
            "HAM_HSL_METADATA_INVALID",
            "Explicit ASCII author and generation time required",
        )
    prefix = f"// $$author={author}$$valid=0$$time={generation_time}$$checksum=".encode(
        "ascii"
    )
    footer = prefix + f"{zlib.crc32(content + prefix):08x}".encode() + b"$$length=000$$"
    footer = footer.replace(b"length=000", f"length={len(footer) + 2:03d}".encode())
    raw = content + footer
    return MethodArtifact(name, "text/x-hsl", raw, sha256(raw).hexdigest())


class HamiltonHslEmitter(HamiltonActionLowering):
    def __init__(
        self,
        fragments: HamiltonTransferFragmentInteractor,
        serializer: HamiltonActionSerializationInteractor,
        *, action_modules=None,
    ):
        super().__init__(fragments, action_modules=action_modules)
        self.serializer = serializer

    def emit(
        self,
        plans: tuple[TransferPlan[HamiltonTransferPayload], ...],
        profile: HamiltonHslProfile,
        libraries: tuple[MethodArtifact, ...],
        final_context: HamiltonDeviceContext,
        traverses: Mapping[str, PipetteTraverse] | None = None,
    ) -> HamiltonCompilationResult:
        from culsma_driver_hamilton.instruments.pipetting.monitoring import HamiltonPipettingMonitoringEmitter
        from culsma_driver_hamilton.instruments.pipetting.recovery import HamiltonMonitoringRecovery
        monitoring = HamiltonPipettingMonitoringEmitter()
        fragments, profile = self.lower(plans, profile, final_context, traverses)
        if profile.monitoring.enabled:
            libraries = HamiltonMonitoringRecovery().libraries(libraries)
        directory, _, entries = method_libraries(libraries)
        functions = (
            "Prep_Initialize_002",
            "Channel_TipPickUp_001",
            "Channel_Aspirate_002",
            "Channel_AdaptiveAspirate",
            "Channel_Dispense_002",
            "Channel_TipOrNeedleEject_001",
        )
        if profile.head96:
            functions += tuple(name for name in entries if name.startswith('Head96'))
        if any(f.pipette_traverse for f in fragments):
            functions += ("MountedTraverse",)
        if any(f not in entries for f in functions):
            raise MethodPreparationError(
                "HAM_OEM_DEPENDENCY_MISSING", "Required SDK pipetting function missing"
            )
        lines = [
            "// Generated Hamilton transfer method: REAL DEVICE CALLS; not VENUS validated or executed.",
            "// Validate channel parameters, layout, liquid class and recovery settings in VENUS.",
            "#define INCLUDED_FROM_METHOD 1",
        ]
        if profile.monitoring.enabled:
            lines += monitoring.headers()
        for resource in profile.resources:
            lines.append("#include " + hsl_string(resource.name))
        lines.append(
            "global device ML_STAR ("
            + hsl_string(profile.layout.name)
            + ', "ML_STAR", hslTrue);'
        )
        lines += method_includes(directory, (entries[name]["name"] for name in functions), profile.monitoring)
        lines += ["variable stepResults[];", "variable resultIndex(0);"]
        for fragment in fragments:
            for volume_array in fragment.volume_arrays:
                for binding in fragment.sequences:
                    if binding.stroke_index == volume_array.stroke_index:
                        lines.append(f"sequence {binding.symbol};")
                lines.append(f"variable {volume_array.symbol}[];")
        lines += [
            "namespace _Method { method main() void {",
            "onerror goto CulsmaFailure;",
            'Trace("[CULSMA] BEGIN generated method; device outcome unknown");',
            "stepResults = CulsmaPipetting::Prep_Initialize_002(ML_STAR, 0);",
        ]
        mapping = []
        for fragment in fragments:
            plan = fragment.plan
            for volume_array in fragment.volume_arrays:
                for binding in fragment.sequences:
                    if binding.stroke_index == volume_array.stroke_index:
                        position = binding.position
                        lines += [
                            f"{binding.symbol}.Add({hsl_string(position.labware_id)}, {hsl_string(position.position)});",
                            f"{binding.symbol}.SetCurrentPosition(1);",
                        ]
                for value in volume_array.values_uL:
                    lines.append(
                        f"{volume_array.symbol}.AddAsLast({hsl_number(value)});"
                    )
                for device_action in fragment.actions:
                    if device_action.stroke_index != volume_array.stroke_index:
                        continue
                    action, function, stroke = (
                        device_action.native_action,
                        device_action.function_name,
                        device_action.stroke,
                    )
                    entry = entries[function]
                    if fragment.pipette_traverse:
                        lines += fragment.pipette_traverse.approach(action, device_action.stroke_index, device_action.channel_index)
                    lines += monitoring.before(device_action, profile)
                    lines.append(
                        self.serializer.execute(
                            device_action, tuple(entry["parameters"])
                        )
                    )
                    mapping.append(
                        HamiltonActionSourceMapping(
                            plan.step_id,
                            plan.span,
                            stroke.aliquot_index,
                            stroke.action_id,
                            action,
                            len(lines),
                            function,
                            directory + "/" + entry["name"],
                            entry["record_guid"],
                            stroke.volume_uL,
                            stroke.tip_index,
                            device_action.channel_index,
                        )
                    )
                    lines += monitoring.after(device_action, profile)
                    lines += [
                        "for (resultIndex=0; resultIndex<stepResults.GetSize(); resultIndex++) {",
                        "Trace("
                        + hsl_string(
                            "[CULSMA] CALL_RETURNED " + stroke.action_id + " " + action
                        )
                        + ', " index=", resultIndex, " value=", stepResults.GetAt(resultIndex));',
                        "}",
                    ]
                    if fragment.pipette_traverse:
                        mask = ''.join('1' if c == device_action.channel_index else '0' for c in range(1, 9))
                        lines += fragment.pipette_traverse.depart(action, mask)
        lines += [
            'Trace("[CULSMA] BODY_RETURNED; cleanup and final device outcome unverified");',
            "onerror goto 0;",
            "return;",
            "CulsmaFailure: {",
            "onerror goto 0;",
            'Trace("[CULSMA] BODY_ERROR; aborting; physical state unknown");',
            "abort;",
            "}",
            "} }",
        ]
        entrypoint = "transfer_generated.hsl"
        artifacts = (
            make_hsl_artifact(entrypoint, lines),
            profile.layout,
            monitoring.contract(fragments, profile),
            *profile.resources,
            *libraries,
        )
        result = HamiltonCompilationResult(
            entrypoint,
            profile.environment_id,
            artifacts,
            plans,
            tuple(mapping),
            final_context,
            profile,
            tuple(fragments),
        )

        if profile.channel_batches:
            from culsma_driver_hamilton.instruments.pipetting.multichannel_emission import HamiltonMultichannelEmission
            result = HamiltonMultichannelEmission().emit(result,self.serializer)
        return self.action_modules.finish(result)

# Compatibility re-export; production calls the owning class directly.
from .tips.lifecycle import validate_tip_lifecycle
from .planning import advance_context
from .compiler import validate_profile
