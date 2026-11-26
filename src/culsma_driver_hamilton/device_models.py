"""Hamilton-local operation plans and execution backend contracts."""
from dataclasses import dataclass
from typing import Protocol
from .models import MethodArtifact
from .operations import TransferIntent
from .processing_models import PreparedHamiltonCentrifuge, PreparedHamiltonHeaterShaker, PreparedHamiltonIncubation, PreparedHamiltonMagnetic
from .motion_models import PreparedHamiltonLabwareMove
from .execution_batch_models import PreparedHamiltonExecutionBatch


@dataclass(frozen=True)
class HamiltonTransferGroupIntent:
    """Ordered members of one method; completion evidence covers the entire method."""
    step_id: str
    members: tuple[TransferIntent, ...]

    def __post_init__(self):
        if (not isinstance(self.step_id,str) or not self.step_id or not isinstance(self.members,tuple)
                or not self.members or any(not isinstance(m,TransferIntent) for m in self.members)
                or len({m.step_id for m in self.members})!=len(self.members)
                or self.step_id in {m.step_id for m in self.members}):
            raise ValueError('HAM_DEVICE_GROUP_INVALID')


@dataclass(frozen=True)
class PreparedHamiltonTransfer:
    intent: TransferIntent | HamiltonTransferGroupIntent
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    configuration_revision: str
    mode: str
    tip_resource: str
    tip_count: int
    start_tip_index: int


@dataclass(frozen=True)
class HamiltonOperationOutcome:
    outcome: str
    evidence: dict
    consumed_tips: int = 0


class HamiltonOperationBackendPort(Protocol):
    def check_ready(self) -> None: ...
    def validate(self, prepared: PreparedHamiltonTransfer | PreparedHamiltonCentrifuge | PreparedHamiltonHeaterShaker | PreparedHamiltonIncubation | PreparedHamiltonLabwareMove | PreparedHamiltonExecutionBatch | PreparedHamiltonMagnetic) -> None: ...
    def execute(self, prepared: PreparedHamiltonTransfer | PreparedHamiltonCentrifuge | PreparedHamiltonHeaterShaker | PreparedHamiltonIncubation | PreparedHamiltonLabwareMove | PreparedHamiltonExecutionBatch | PreparedHamiltonMagnetic, attempt_id: str) -> HamiltonOperationOutcome: ...
    def close(self) -> None: ...
