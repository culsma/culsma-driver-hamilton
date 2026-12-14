"""Immutable Hamilton-owned device-method contracts; no language semantic model."""
from dataclasses import dataclass
from pathlib import Path


class MethodPreparationError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.diagnostics = ()
        self.reporting_issues = ()


@dataclass(frozen=True)
class HamiltonMethodRequest:
    method_id: str
    environment_id: str
    layout_path: Path | None = None


@dataclass(frozen=True)
class MethodArtifact:
    name: str
    media_type: str
    content: bytes
    sha256: str


@dataclass(frozen=True)
class NativeActionRef:
    action_id: str
    command_id: str
    record_guid: str


@dataclass(frozen=True)
class MethodEvidence:
    observation: str
    source: str
    cleanup: str
    remote_file_identity: str = "not_verified"


@dataclass(frozen=True)
class PreparedHamiltonMethod:
    method_id: str
    environment_id: str
    entrypoint: str
    artifacts: tuple[MethodArtifact, ...]
    actions: tuple[NativeActionRef, ...]
    external_requirements: tuple[str, ...]
    prior_template_evidence: MethodEvidence
    status: str = "prepared"
    current_execution: str = "not_submitted"
    final_pose: str = "unknown"


@dataclass(frozen=True)
class HamiltonHead96TipCycleIntent:
    step_id: str
    sequence_name: str
    labware_id: str
    position_count: int
    hold_seconds: int


@dataclass(frozen=True)
class HamiltonNativeFragment:
    lines: tuple[str, ...]
    action_lines: tuple[tuple[NativeActionRef, int], ...]


@dataclass(frozen=True)
class HamiltonHead96ReferenceContract:
    """Caller-selected reference bindings; not vendor-verified capability facts."""
    initialize_method: str
    pickup_method: str
    return_method: str
    stp_sha256: str
    layout_sha256: str
    labware_id: str


@dataclass(frozen=True)
class HamiltonHead96ReferenceProfile:
    entrypoint: str
    stp: MethodArtifact
    layout: MethodArtifact
    initialize_record: str
    pickup_record: str
    return_record: str
    header_comments: tuple[str, ...]
    author: str
    generation_time: str
    contract: HamiltonHead96ReferenceContract


@dataclass(frozen=True)
class HamiltonNativeGenerationResult:
    hsl: MethodArtifact
    dependencies: tuple[MethodArtifact, ...]
    actions: tuple[NativeActionRef, ...]
    source_mapping: tuple[tuple[str, NativeActionRef, int], ...]
    status: str = "generated"
    current_execution: str = "not_submitted"
