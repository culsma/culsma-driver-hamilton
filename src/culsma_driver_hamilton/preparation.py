"""Validate vendor-file integrity and linkage, without claiming VENUS validation."""
from hashlib import sha256
from pathlib import PurePosixPath
import re
import zlib
from .contracts import HamiltonMethodCatalog
from .models import HamiltonMethodRequest, PreparedHamiltonMethod, MethodPreparationError


def validate_method(prepared: PreparedHamiltonMethod) -> None:
    if (prepared.status, prepared.current_execution, prepared.final_pose) != ("prepared", "not_submitted", "unknown"):
        raise MethodPreparationError("HAM_STATUS_INVALID", "Preparation cannot assert device execution or final pose")
    names = [a.name for a in prepared.artifacts]
    if len(names) != len(set(names)):
        raise MethodPreparationError("HAM_ARTIFACT_INVALID", "Duplicate artifact names")
    for artifact in prepared.artifacts:
        if (not artifact.name or PurePosixPath(artifact.name).name != artifact.name
                or "\\" in artifact.name or artifact.name in {".", "..", "manifest.json"}):
            raise MethodPreparationError("HAM_ARTIFACT_INVALID", "Artifact name must be a simple filename")
        if sha256(artifact.content).hexdigest() != artifact.sha256:
            raise MethodPreparationError("HAM_ARTIFACT_CHANGED", "Artifact hash mismatch: " + artifact.name)
        match = re.search(rb"checksum=([0-9a-f]{8})", artifact.content)
        if not match or match[1] != f"{zlib.crc32(artifact.content[:match.start(1)]):08x}".encode():
            raise MethodPreparationError("HAM_CHECKSUM_INVALID", "Invalid vendor CRC: " + artifact.name)
        if artifact.name.endswith((".hsl", ".stp")):
            artifact.content.decode("ascii")
            if b"\n" in artifact.content.replace(b"\r\n", b""):
                raise MethodPreparationError("HAM_ENCODING_INVALID", "HSL/STP requires preserved ASCII/CRLF")
    by_name = {a.name: a.content for a in prepared.artifacts}
    if not prepared.entrypoint.endswith(".hsl") or prepared.entrypoint not in by_name:
        raise MethodPreparationError("HAM_DEPENDENCY_MISSING", "HSL entrypoint missing")
    stp_name = prepared.entrypoint[:-4] + ".stp"
    if stp_name not in by_name:
        raise MethodPreparationError("HAM_DEPENDENCY_MISSING", "Matching STP missing")
    hsl, stp = by_name[prepared.entrypoint].decode("ascii"), by_name[stp_name].decode("ascii")
    layouts = re.findall(r'global device ML_STAR \("([^"\n]+\.lay)"', hsl)
    if len(layouts) != 1 or layouts[0] not in by_name:
        raise MethodPreparationError("HAM_DEPENDENCY_MISSING", "Referenced layout missing")
    calls = re.findall(r'ML_STAR\._([A-Za-z0-9_]+)\("([a-z0-9_]+)"\)', hsl)
    if calls != [(a.command_id, a.record_guid) for a in prepared.actions]:
        raise MethodPreparationError("HAM_ACTION_MAPPING_INVALID", "Native calls differ from catalog order")
    records = re.findall(r'DataDef,HxPars,3,([^,]+),', stp)
    if set(records) != {a.record_guid for a in prepared.actions}:
        raise MethodPreparationError("HAM_ACTION_MAPPING_INVALID", "STP record GUID linkage differs")


class HamiltonMethodPreparer:
    def __init__(self, catalog: HamiltonMethodCatalog):
        self.catalog = catalog

    def prepare_method(self, request: HamiltonMethodRequest) -> PreparedHamiltonMethod:
        prepared = self.catalog.load(request)
        validate_method(prepared)
        return prepared
