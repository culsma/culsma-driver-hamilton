"""One Hamilton method and its frozen ordered operation coverage."""
from .action_results import PreparedActionResult
from dataclasses import dataclass
from .models import MethodArtifact


def execution_batch_trace_step_id(intent, kind):
    """Keep generated HSL independent of the OS run's release effect ID."""
    if kind == 'magnetic_release':
        return f'{intent.producer_step_id}/condition-release'
    return intent.step_id


@dataclass(frozen=True)
class HamiltonExecutionBatchIntent:
    step_id: str
    member_step_ids: tuple[str, ...]


@dataclass(frozen=True)
class PreparedHamiltonExecutionBatch(PreparedActionResult):
    intent: HamiltonExecutionBatchIntent
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    configuration_revision: str
    mode: str
    tip_resource: str
    tip_count: int
    start_tip_index: int
    initial_motion: dict | None
    final_motion: dict | None
