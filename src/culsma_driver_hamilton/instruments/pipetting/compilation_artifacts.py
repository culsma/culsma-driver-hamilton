"""Validate/export generated method bundles; no runtime/device outcome inference."""
from culsma_driver_hamilton.instruments.pipetting.tips.lifecycle import TipLifecycle
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import zlib
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonCompilationResult
from culsma_driver_hamilton.instruments.pipetting.compiler import validate_profile
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.catalog import library_directory, SdkPipettingCatalog, TRAVERSE_HEADERS
from culsma_driver_hamilton.instruments.pipetting.planning import advance_context


def expected_source_actions(result):
    """Use declared lowering membership while retaining ordinary stroke checks.

    A module can replace several source actions with one native action. Its
    member identities determine coverage; its descriptive purpose stays owned
    by the module. No particular action implementation is selected here.
    """
    strokes = {(p.step_id, s.action_id): (p, s) for p in result.plans for s in p.payload.strokes}
    lowered, emitted = set(), {}
    for fragment in result.fragments:
        for action in fragment.actions:
            members = action.source_members or ((fragment.plan.step_id, fragment.plan.span,
                action.stroke.action_id, action.stroke.aliquot_index),)
            seen = set()
            for step, span, identity, aliquot in members:
                key = (step, identity)
                if key not in strokes or key in seen:
                    raise MethodPreparationError('HAM_SOURCE_MAPPING_INVALID', 'Invalid lowered source membership')
                plan, stroke = strokes[key]
                if span != plan.span or aliquot != stroke.aliquot_index:
                    raise MethodPreparationError('HAM_SOURCE_MAPPING_INVALID', 'Invalid lowered source identity')
                seen.add(key)
                if action.source_members:
                    lowered.add(key)
                emitted.setdefault(key, []).append((action.native_action,
                    None if action.source_members else 'transfer'))
    rows = []
    for key, (plan, stroke) in strokes.items():
        calls = emitted[key] if key in lowered else [(name, 'transfer') for name in stroke.native_actions()]
        rows.extend((plan, stroke, [name], purpose) for name, purpose in calls)
    return rows


def validate_compilation_result(result: HamiltonCompilationResult) -> None:
    if not result.plans or result.environment_id != result.final_planning_context.environment_id:
        raise MethodPreparationError("HAM_RESULT_INVALID", "Missing plans or environment mismatch")
    if len(result.fragments) != len(result.plans) or any(f.plan != p for f, p in zip(result.fragments, result.plans)):
        raise MethodPreparationError("HAM_FRAGMENT_INVALID", "One matching fragment per transfer is required")
    TipLifecycle().validate_plan(result.plans, result.profile)
    current = result.plans[0].payload.planning_context
    validate_profile(current, result.profile)
    for plan in result.plans:
        current = advance_context(current, plan)
    if current != result.final_planning_context:
        raise MethodPreparationError("HAM_RESULT_INVALID", "Final planning state mismatch")
    artifacts = {}
    for artifact in result.artifacts:
        path = PurePosixPath(artifact.name)
        if (not artifact.name or path.is_absolute() or ".." in path.parts
                or str(path) != artifact.name or any(c in artifact.name for c in ('\\', '"', '\x00', '\r', '\n'))
                or artifact.name == "manifest.json" or artifact.name in artifacts):
            raise MethodPreparationError("HAM_ARTIFACT_INVALID", "Unsafe or duplicate artifact path")
        if sha256(artifact.content).hexdigest() != artifact.sha256:
            raise MethodPreparationError("HAM_ARTIFACT_CHANGED", artifact.name)
        artifacts[artifact.name] = artifact.content
    if result.entrypoint != "transfer_generated.hsl" or result.entrypoint not in artifacts:
        raise MethodPreparationError("HAM_RESULT_INVALID", "Invalid generated entrypoint")
    raw = artifacts[result.entrypoint]
    match = re.search(rb"checksum=([0-9a-f]{8})", raw)
    if not match or match[1] != f"{zlib.crc32(raw[:match.start(1)]):08x}".encode():
        raise MethodPreparationError("HAM_CHECKSUM_INVALID", "Generated HSL CRC mismatch")
    if b"\n" in raw.replace(b"\r\n", b""):
        raise MethodPreparationError("HAM_ENCODING_INVALID", "Generated HSL must use CRLF")
    source = raw.decode("ascii")
    from culsma_driver_hamilton.instruments.pipetting.catalog import LIVE_ASPIRATION_HEADERS
    for include in re.findall(r'^#include "([^"\r\n]+)"', source, re.M):
        if include in LIVE_ASPIRATION_HEADERS and '#include "pipetting_sdk/Channel_AdaptiveAspirate.hsl"' in source:
            continue
        if include in TRAVERSE_HEADERS and any(f.pipette_traverse for f in result.fragments):
            continue
        if include not in artifacts and not (result.profile.monitoring.enabled and include in {"HSLML_STARLib.hsl", "HSLMlStarStepReturnLib.hsl"}):
            raise MethodPreparationError("HAM_DEPENDENCY_MISSING", include)
    directory = library_directory(artifacts)
    provenance = artifacts[directory + "/provenance.json"]
    if sha256(provenance).hexdigest() != SdkPipettingCatalog.manifest_digest:
        raise MethodPreparationError("HAM_OEM_PROVENANCE_CHANGED", "Missing or changed SDK manifest")
    entries = json.loads(provenance)["files"]
    monitored = {}
    if result.profile.monitoring.enabled:
        from culsma_driver_hamilton.instruments.pipetting.recovery import HamiltonMonitoringRecovery
        catalog = SdkPipettingCatalog()
        monitored = {a.name: a.sha256 for a in HamiltonMonitoringRecovery().libraries(catalog.load())}
    for entry in entries:
        library = artifacts.get(directory + "/" + entry["name"], b"")
        expected = monitored.get(directory + "/" + entry["name"], entry["sha256"])
        if sha256(library).hexdigest() != expected:
            raise MethodPreparationError("HAM_OEM_LIBRARY_CHANGED", entry["name"])
    function_entries = {e["function"]: e for e in entries if e["name"].endswith(".hsl")}
    source_lines = source.splitlines()
    expected_strokes = expected_source_actions(result)
    for fragment in result.preparation_fragments:
        actions = fragment.actions
        if (len(actions) != 2 or [a.native_action for a in actions] != ['tip_pickup', 'tip_eject']
                or actions[0].stroke != actions[1].stroke or actions[0].stroke.volume_uL != 0
                or fragment.plan not in result.plans):
            raise MethodPreparationError('HAM_SOURCE_MAPPING_INVALID', 'Invalid tip preparation')
        expected_strokes.append((fragment.plan, actions[0].stroke, ['tip_pickup', 'tip_eject'], 'tip_staging'))
    if len(result.source_mapping) != sum(len(calls) for _, _, calls, _ in expected_strokes):
        raise MethodPreparationError("HAM_SOURCE_MAPPING_INVALID", "Incomplete native call mapping")
    offset = 0
    for plan, stroke, expected_calls, purpose in expected_strokes:
        group = result.source_mapping[offset:offset + len(expected_calls)]
        offset += len(expected_calls)
        if [m.native_action for m in group] != expected_calls or any(
                (m.purpose != purpose if purpose is not None else
                 not isinstance(m.purpose, str) or not m.purpose) for m in group):
            raise MethodPreparationError("HAM_SOURCE_MAPPING_INVALID", "Native action order mismatch")
        for mapping in group:
            if mapping.function_name.startswith('Head96'):
                from culsma_driver_hamilton.instruments.pipetting.head96_emission import FUNCTIONS
                allowed = {FUNCTIONS[mapping.native_action]}
                if mapping.native_action == 'tip_pickup':
                    allowed.update(('Head96PickUpPartial', 'Head96PickUpRows'))
                if result.profile.head96 is None or mapping.function_name not in allowed:
                    raise MethodPreparationError('HAM_SOURCE_MAPPING_INVALID','Unexpected MPH96 action')
            width = 96 if mapping.function_name.startswith("Head96") else 8
            if (not 1 <= mapping.channel_index <= width
                    or not 1 <= mapping.hsl_line <= len(source_lines)):
                raise MethodPreparationError('HAM_SOURCE_MAPPING_INVALID','Invalid native channel or line')
            mask=re.search(rf'"([01]{{{width}}})"',source_lines[mapping.hsl_line-1])
            if mask is None or mask[1][mapping.channel_index-1]!='1':
                raise MethodPreparationError('HAM_SOURCE_MAPPING_INVALID','Reported channel is absent from emitted mask')
            entry = function_entries.get(mapping.function_name)
            if (entry is None or mapping.library != directory + "/" + entry["name"] or mapping.record_guid != entry["record_guid"]
                    or mapping.step_id != plan.step_id or mapping.span != plan.span or mapping.aliquot_index != stroke.aliquot_index
                    or mapping.stroke_id != stroke.action_id or mapping.tip_index != stroke.tip_index or mapping.volume_uL != stroke.volume_uL
                    or not 1 <= mapping.hsl_line <= len(source_lines)
                    or not source_lines[mapping.hsl_line-1].startswith("stepResults = CulsmaPipetting::" + mapping.function_name + "(")):
                raise MethodPreparationError("HAM_SOURCE_MAPPING_INVALID", "Invalid source/library/line association")
    calls = re.findall(r"stepResults = CulsmaPipetting::(\w+)\(", source)
    if calls != ["Prep_Initialize_002", *(m.function_name for m in sorted({m.hsl_line:m for m in result.source_mapping}.values(), key=lambda m:m.hsl_line))]:
        raise MethodPreparationError("HAM_SOURCE_MAPPING_INVALID", "Unmapped or reordered SDK pipetting call")


def build_compilation_manifest(result: HamiltonCompilationResult) -> dict:
    validate_compilation_result(result)
    profile = result.profile
    return {
        "schema": "hamilton_resolved_transfer_compilation_v1", "scope": "resolved_explicit_volume_transfers",
        "entrypoint": result.entrypoint, "environment_id": result.environment_id,
        "status": "generated", "contains_device_calls": True,
        "vendor_validation": "not_performed", "simulation": "not_run",
        "current_execution": "not_submitted", "physical_execution_supported": False,
        "body_outcome": "unknown", "cleanup_outcome": "unknown", "final_pose": "unknown",
        "external_requirements_verification": "not_performed",
        "external_requirements": ["VENUS syntax/compilation and explicit simulation", "installed device configuration and labware/rack definitions", "deck identity, liquid heights, source inventory, target capacity and actual tip stock", "installed liquid class and pipetting error-recovery review", "site-specific loading and hardware validation"],
        "profile": {"scope": "shared_defaults; effective parameters are recorded per statement action",
            "channel_index": profile.channel_index, "channel_use": profile.channel_use,
            "monitoring": profile.monitoring.as_dict(),
            "dispense_mode": profile.dispense_mode, "aspiration_height_mm": profile.aspiration_height_mm,
            "dispense_height_mm": profile.dispense_height_mm, "waste_position": asdict(profile.waste_position),
            "tip_positions": [asdict(p) for p in profile.tip_positions]},
        "final_planning_context": asdict(result.final_planning_context),
        "source_mapping": [asdict(m) for m in result.source_mapping],
        "layout_configuration": {
            "mode": "supplied_unchanged", "name": profile.layout.name, "sha256": profile.layout.sha256,
            "binding_validation": "declared_positions_only" if profile.layout_contract else "not_declared",
            "native_layout_parsing": "not_performed", "physical_loading": "unknown",
            "container_bindings": [asdict(b) for b in result.plans[0].payload.planning_context.bindings],
            "declared_objects": [asdict(o) for o in profile.layout_contract.objects] if profile.layout_contract else [],
            "installed_definition_validation": "not_performed",
        },
        "head_selection": json.loads(next((a.content for a in result.artifacts if a.name == "head-selection.json"), b"null")),
        "statement_fragments": [{"step_id": f.plan.step_id,
            **({"pipette_traverse": asdict(f.pipette_traverse)} if f.pipette_traverse else {}),
            "required_functions": list(f.required_functions),
            "sequences": [asdict(b) for b in f.sequences],
            "volume_arrays": [asdict(a) for a in f.volume_arrays],
            "actions": [{"native_action": a.native_action, "function_name": a.function_name,
                "stroke_id": a.stroke.action_id, "stroke_index": a.stroke_index,
                "parameters": [asdict(p) for p in a.arguments]} for a in f.actions]} for f in result.fragments],
        "constraint_resolutions": [{"step_id": p.step_id,
            "preferences": [asdict(r) for r in p.payload.constraint_resolutions]} for p in result.plans
            if p.payload.constraint_resolutions],
        "resource_effects": [{"step_id": p.step_id, "effects": [asdict(e) for e in p.resource_effects]} for p in result.plans],
        "artifacts": [{"path": a.name, "sha256": a.sha256, "media_type": a.media_type, "size_bytes": len(a.content)} for a in result.artifacts],
    }


class HamiltonCompilationWriter:
    def write(self, result: HamiltonCompilationResult, output_directory: Path) -> Path:
        manifest = build_compilation_manifest(result)
        destination = Path(output_directory)
        if destination.exists():
            raise MethodPreparationError("HAM_OUTPUT_EXISTS", "Output directory must not already exist")
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".hamilton-compilation-", dir=destination.parent))
        try:
            for artifact in result.artifacts:
                target = staging / artifact.name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(artifact.content)
            (staging / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            destination.mkdir()
            try:
                for item in staging.iterdir():
                    shutil.move(str(item), str(destination / item.name))
            except Exception:
                shutil.rmtree(destination)
                raise
        finally:
            shutil.rmtree(staging)
        return destination / "manifest.json"

# Compatibility re-export; production calls the owning class directly.
from .tips.lifecycle import validate_tip_lifecycle
