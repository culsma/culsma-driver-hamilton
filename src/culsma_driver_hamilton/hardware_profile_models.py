"""Immutable hardware identities and resolved native plate placement."""
from dataclasses import dataclass
from enum import StrEnum

from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse


class HamiltonGripSide(StrEnum):
    SHORT = 'short'
    LONG = 'long'


@dataclass(frozen=True)
class HamiltonHardwareProfileRef:
    id: str
    revision: int
    sha256: str


@dataclass(frozen=True)
class MountedTraverseProfile:
    handoff_digest: str
    handoff_model: str
    clearance: HamiltonHardwareProfileRef
    tip: HamiltonHardwareProfileRef
    heights: PipetteTraverse


@dataclass(frozen=True)
class HamiltonResolvedPlatePlacement:
    installation_id: str
    installation_revision: int
    support_model: str
    home: str | None
    endpoint: str
    carrier: str
    site: str
    track: str
    origin_mm: tuple[float, float, float]
    profile: HamiltonHardwareProfileRef
    plate_model: str
    native_angle_deg: float
    handoff_model_id: str | None = None
    handoff_bundle_sha256: str | None = None
    traverse: MountedTraverseProfile | None = None
