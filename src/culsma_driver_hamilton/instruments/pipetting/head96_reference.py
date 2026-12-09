"""Generate the test14 reference format from a typed tip cycle, without reading expected HSL.

This is an internal device-action generation path, not Culsma Transfer semantics.
Native STP/LAY are explicit pinned inputs; unknown parameter formats are never rewritten.
"""
from hashlib import sha256
from pathlib import PurePosixPath
import re
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.models import (HamiltonHead96TipCycleIntent, HamiltonHead96ReferenceProfile,
    HamiltonNativeFragment, HamiltonNativeGenerationResult, MethodPreparationError, NativeActionRef)
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string, hsl_number


def native_result_lines(action: NativeActionRef, result_label: str) -> list[str]:
    if not re.fullmatch(r"[A-Za-z0-9_]+", action.command_id) or not re.fullmatch(r"[a-z0-9_]+", action.record_guid):
        raise MethodPreparationError("HAM_NATIVE_ID_INVALID", "Native IDs must be explicit safe tokens")
    return [
        f"    stepResults=ML_STAR._{action.command_id}({hsl_string(action.record_guid)});",
        "    for (resultIndex=0; resultIndex<stepResults.GetSize(); resultIndex++)",
        '    { Trace(' + hsl_string("[B4_TIP_RETURN] " + result_label + " index=") + ', resultIndex, " value=", stepResults.GetAt(resultIndex)); }',
    ]


def read_reference_stp_records(content: bytes) -> dict[str, str]:
    """Only recognize the reference's text HxPars envelope, not a general STP decoder."""
    try:
        text = content.decode("ascii")
    except UnicodeDecodeError as error:
        raise MethodPreparationError("HAM_REFERENCE_STP_UNSUPPORTED", "Text reference STP required") from error
    matches = re.findall(r"^DataDef,HxPars,3,([^,\r\n]+),\r\n\[\r\n(.*?)\r\n\];", text, re.M | re.S)
    records = dict(matches)
    if len(records) != len(matches) or not records:
        raise MethodPreparationError("HAM_REFERENCE_STP_INVALID", "Unique HxPars records required")
    return records


def read_reference_stp_field(record: str, field: str) -> str:
    values = re.findall(r'^"' + re.escape(field) + r'",\r\n"([^"\r\n]*)"[,\r\n]', record, re.M)
    if len(values) != 1:
        raise MethodPreparationError("HAM_REFERENCE_STP_INVALID", "Missing or repeated field: " + field)
    return values[0]


def validate_head96_reference(intent: HamiltonHead96TipCycleIntent, profile: HamiltonHead96ReferenceProfile) -> None:
    contract = profile.contract
    for method in (contract.initialize_method, contract.pickup_method, contract.return_method):
        if not isinstance(method, str) or not re.fullmatch(r"[A-Za-z0-9_]+", method):
            raise MethodPreparationError("HAM_NATIVE_ID_INVALID", "Explicit safe reference method required")
    for digest in (contract.stp_sha256, contract.layout_sha256):
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise MethodPreparationError("HAM_REFERENCE_PROFILE_UNSUPPORTED", "Explicit reference fingerprint required")
    if (not isinstance(intent.step_id, str) or not intent.step_id.strip()
            or not isinstance(intent.sequence_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", intent.sequence_name)
            or isinstance(intent.position_count, bool) or not isinstance(intent.position_count, int) or intent.position_count != 96
            or intent.labware_id != contract.labware_id
            or isinstance(intent.hold_seconds, bool) or not isinstance(intent.hold_seconds, int) or not 0 < intent.hold_seconds <= 3600):
        raise MethodPreparationError("HAM_REFERENCE_INTENT_UNSUPPORTED", "Full 96-head cycle and explicit positive hold required")
    hsl_string(intent.labware_id)
    for artifact in (profile.stp, profile.layout):
        if (PurePosixPath(artifact.name).name != artifact.name or not artifact.name.isascii()
                or any(c in artifact.name for c in ('\\', '"', '\r', '\n', '\x00'))
                or sha256(artifact.content).hexdigest() != artifact.sha256):
            raise MethodPreparationError("HAM_REFERENCE_ARTIFACT_INVALID", "Pinned simple artifact name required")
    if (not profile.entrypoint.endswith('.hsl') or profile.entrypoint[:-4]+'.stp' != profile.stp.name
            or not profile.layout.name.endswith('.lay')):
        raise MethodPreparationError("HAM_REFERENCE_ARTIFACT_INVALID", "Entrypoint must own its matching STP")
    if profile.stp.sha256 != contract.stp_sha256 or profile.layout.sha256 != contract.layout_sha256:
        raise MethodPreparationError("HAM_REFERENCE_PROFILE_UNSUPPORTED", "Artifacts differ from the supplied reference contract")
    if not isinstance(profile.header_comments, tuple):
        raise MethodPreparationError("HAM_REFERENCE_HEADER_INVALID", "Comment tuple required")
    for line in profile.header_comments:
        if not isinstance(line, str) or not line.startswith('//') or '\r' in line or '\n' in line or not line.isascii():
            raise MethodPreparationError("HAM_REFERENCE_HEADER_INVALID", "Annotations must be single ASCII comments")
    records = read_reference_stp_records(profile.stp.content)
    guids = (profile.initialize_record, profile.pickup_record, profile.return_record)
    if len(set(guids)) != 3 or set(records) != set(guids):
        raise MethodPreparationError("HAM_REFERENCE_STP_INVALID", "Exact initialize/pickup/return records required")
    expected = (
        (guids[0], {"1StepName": "Initialize", "3AlwaysInitialize": "0"}),
        (guids[1], {"1StepName": "Head96TipPickUp", "1SequenceObject": "ML_STAR."+intent.sequence_name,
                    "1SequenceName": "ML_STAR."+intent.sequence_name, "1ChannelPattern": "1"*96,
                    "3Head96ReducedMode": "0", "3SequenceCounting": "0"}),
        (guids[2], {"1StepName": "Head96TipEject", "1SequenceObject": "ML_STAR."+intent.sequence_name,
                    "1SequenceName": "ML_STAR."+intent.sequence_name, "3SequenceCounting": "0"}),
    )
    for guid, fields in expected:
        fields["1CommandStepFileGuid"] = guid
        for field, value in fields.items():
            if read_reference_stp_field(records[guid], field) != value:
                raise MethodPreparationError("HAM_REFERENCE_BINDING_MISMATCH", field)


class HamiltonHead96TipCycleInteractor:
    def execute(self, intent: HamiltonHead96TipCycleIntent, profile: HamiltonHead96ReferenceProfile) -> HamiltonNativeFragment:
        validate_head96_reference(intent, profile)
        sequence = "ML_STAR." + intent.sequence_name
        pickup = NativeActionRef("tip_pickup", profile.contract.pickup_method, profile.pickup_record)
        returned = NativeActionRef("tip_return", profile.contract.return_method, profile.return_record)
        seconds = hsl_number(intent.hold_seconds)
        lines = [f"    {sequence}.SetCurrentPosition(1);",
                 '    Trace("[B4_TIP_RETURN] PICKUP_REQUEST: full 96 tips at B4; Z will move");']
        mapping = [(pickup, len(lines)+1)]
        lines += native_result_lines(pickup, "PICKUP_RESULT")
        lines += [
            f'    Trace("[B4_TIP_RETURN] PICKUP_CALL_RETURNED; hold {seconds} seconds, then automatic return; keep covers closed");',
            f"    if (observationTimer.SetTimer({seconds}) == 0)",
            '    { Trace("[B4_TIP_RETURN] TIMER_ERROR before return; aborting"); abort; }',
            "    if (observationTimer.WaitTimer(hslFalse) == 0)",
            '    { Trace("[B4_TIP_RETURN] TIMER_ERROR before return; aborting"); abort; }',
            "", f"    {sequence}.SetCurrentPosition(1);", f"    {sequence}.SetMax({sequence}.GetTotal());",
            '    Trace("[B4_TIP_RETURN] RETURN_REQUEST: same B4 rack, same 96 positions; NOT waste");',
        ]
        mapping.append((returned, len(lines)+1))
        lines += native_result_lines(returned, "RETURN_RESULT")
        lines.append('    Trace("[B4_TIP_RETURN] RETURN_CALL_RETURNED");')
        return HamiltonNativeFragment(tuple(lines), tuple(mapping))


class HamiltonHead96ReferenceMethodInteractor:
    def __init__(self, cycle: HamiltonHead96TipCycleInteractor):
        self.cycle = cycle

    def execute(self, intent: HamiltonHead96TipCycleIntent, profile: HamiltonHead96ReferenceProfile) -> HamiltonNativeGenerationResult:
        fragment = self.cycle.execute(intent, profile)
        sequence = "ML_STAR." + intent.sequence_name
        count = hsl_number(intent.position_count)
        lines = [*profile.header_comments,
            "global device ML_STAR (" + hsl_string(profile.layout.name) + ', "ML_STAR", hslTrue);',
            "variable stepResults[];", "variable resultIndex(0);", "string resolvedLabware;", "timer observationTimer;",
            "namespace _Method { method main( ) void {",
            '    Trace("[B4_TIP_RETURN] BEGIN revision=1 PICK_UP_AND_RETURN_NO_LIQUID");',
            f"    {sequence}.SetCurrentPosition(1);", f"    {sequence}.SetMax({sequence}.GetTotal());",
            f"    resolvedLabware={sequence}.GetLabwareId();",
            f"    if (({sequence}.GetTotal() != {count}) || (resolvedLabware.Compare({hsl_string(intent.labware_id)}) != 0))",
            "    {", '        Trace(' + hsl_string(f'[B4_TIP_RETURN] BLOCKED: expected {count} positions in {intent.labware_id}') + ');',
            "        abort;", "    }",
            '    Trace("[B4_TIP_RETURN] MAP column=B row=4 carrier=CAR_5TIP_0002 site=4 labware=", resolvedLabware);',
            '    Trace("[B4_TIP_RETURN] INITIALIZE_REQUEST: possible multi-axis motion");',
        ]
        initialized = NativeActionRef("initialize", profile.contract.initialize_method, profile.initialize_record)
        mapping = [("method.initialize", initialized, len(lines)+1)]
        lines += native_result_lines(initialized, "INIT_RESULT")
        lines.append("")
        offset = len(lines)
        mapping += [(intent.step_id, action, offset+line) for action, line in fragment.action_lines]
        lines += fragment.lines
        lines += [
            '    Trace("[B4_TIP_RETURN] END: inspect device results; automatic cleanup follows; visually confirm tips back in B4 after completion");',
            "} }",
        ]
        artifact = make_hsl_artifact(profile.entrypoint, lines, author=profile.author, generation_time=profile.generation_time)
        return HamiltonNativeGenerationResult(artifact, (profile.stp, profile.layout),
            (initialized, *(a for a, _ in fragment.action_lines)), tuple(mapping))
