"""Resolved carrier movement, independent of OS classes and liquid semantics."""
from .action_results import PreparedActionResult
from dataclasses import dataclass
from typing import ClassVar
from .models import MethodArtifact


@dataclass(frozen=True)
class HamiltonCarrierRef:
    namespace: str
    carrier_id: str
    instance_id: str | None = None

    def __post_init__(self):
        if any(type(v) is not str or not v.strip() for v in (self.namespace, self.carrier_id)):
            raise ValueError('HAM_MOTION_CARRIER_INVALID')
        if self.instance_id is not None and (type(self.instance_id) is not str or not self.instance_id):
            raise ValueError('HAM_MOTION_CARRIER_INVALID')


@dataclass(frozen=True)
class HamiltonLabwareMoveIntent:
    step_id: str
    carrier: HamiltonCarrierRef
    labware: str
    source: str
    destination: str
    position_revision: int

    def __post_init__(self):
        if (not isinstance(self.carrier, HamiltonCarrierRef)
                or any(type(v) is not str or not v.strip()
                       for v in (self.step_id, self.labware, self.source, self.destination))
                or type(self.position_revision) is not int or self.position_revision < 0):
            raise ValueError('HAM_MOTION_INTENT_INVALID')


@dataclass(frozen=True)
class PreparedHamiltonLabwareMove(PreparedActionResult):
    intent: HamiltonLabwareMoveIntent
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    configuration_revision: str
    mode: str
    tip_count: ClassVar[int] = 0
