"""Read-only trace observations, never authority to complete an OS operation.

A method path associates a trace with a candidate, not with an authenticated
execution attempt. A returned call is not a successful action. Neither a body
marker nor End method proves cleanup success, physical state or measured volume.
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class HamiltonTraceRequest:
    manifest_path: Path
    trace_path: Path
    expected_method_path: str
    encoding: str = "cp1252"


@dataclass(frozen=True)
class HamiltonTraceEvent:
    line: int
    timestamp: str
    source: str
    operation: str
    status: str
    detail: str
    raw: str


@dataclass(frozen=True)
class HamiltonActionReturnObservation:
    step_id: str
    stroke_id: str
    native_action: str
    events: tuple[HamiltonTraceEvent, ...]


@dataclass(frozen=True)
class HamiltonMethodTraceReport:
    manifest_sha256: str
    trace_sha256: str
    method_path: str
    analysis_complete: tuple[HamiltonTraceEvent, ...]
    execution_start: tuple[HamiltonTraceEvent, ...]
    body_returned: tuple[HamiltonTraceEvent, ...]
    body_error: tuple[HamiltonTraceEvent, ...]
    execute_complete: tuple[HamiltonTraceEvent, ...]
    end_method_complete: tuple[HamiltonTraceEvent, ...]
    action_returns: tuple[HamiltonActionReturnObservation, ...]
    attention_events: tuple[HamiltonTraceEvent, ...]
    diagnostics: tuple[str, ...]

    @property
    def mode(self) -> str:
        return "unknown"

    @property
    def outcome(self) -> str:
        return "unknown"

    @property
    def authorizes_material_registration(self) -> bool:
        return False
