"""Hamilton-owned processing contracts; material semantics remain with Culsma."""
from .action_results import PreparedActionResult
from dataclasses import dataclass
from typing import ClassVar
from .models import MethodArtifact
from .operations import ResolvedContainerRef


HHS_VORTEX_ENTRYPOINT = 'hhs_tube_vortex_local.json'
HHS_VORTEX_SCHEMA = 'hamilton_local_hhs_tube_vortex_v1'
HHS_VORTEX_RATE_RANGE_RPM = (100, 2500)
HHS_VORTEX_MAXIMUM_SECONDS = 3600


@dataclass(frozen=True)
class HamiltonCentrifugeIntent:
    capability: ClassVar[str] = 'centrifuge'
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    drive_value: float
    drive_unit: str
    duration_seconds: float

    def __post_init__(self):
        if (not isinstance(self.step_id, str) or not self.step_id.strip()
                or not isinstance(self.targets, tuple) or not self.targets
                or any(not isinstance(t, ResolvedContainerRef) for t in self.targets)
                or len(set(self.targets)) != len(self.targets)):
            raise ValueError('HAM_HIG_INTENT_INVALID')


@dataclass(frozen=True)
class PreparedHamiltonCentrifuge(PreparedActionResult):
    intent: HamiltonCentrifugeIntent
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    configuration_revision: str
    mode: str
    tip_count: ClassVar[int] = 0


def validate_processing_targets(step_id, targets):
    if (not isinstance(step_id, str) or not step_id.strip()
            or not isinstance(targets, tuple) or not targets
            or any(not isinstance(t, ResolvedContainerRef) for t in targets)
            or len(set(targets)) != len(targets)):
        raise ValueError('HAM_HHS_INTENT_INVALID')


@dataclass(frozen=True)
class HamiltonEnvironmentCondition:
    name: str
    value: float
    unit: str


@dataclass(frozen=True)
class HamiltonThermalHoldIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    temperature_celsius: float
    duration_seconds: float
    environment_conditions: tuple[HamiltonEnvironmentCondition, ...] = ()
    capability: ClassVar[str] = 'thermal_hold'

    def __post_init__(self):
        validate_processing_targets(self.step_id, self.targets)


@dataclass(frozen=True)
class HamiltonOrbitalShakeIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    rate_rpm: int
    duration_seconds: float
    temperature_celsius: float | None = None
    capability: ClassVar[str] = 'orbital_shake'

    def __post_init__(self):
        validate_processing_targets(self.step_id, self.targets)


@dataclass(frozen=True)
class HamiltonVortexIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    rate_rpm: int
    duration_seconds: float
    capability: ClassVar[str] = 'vortex'

    def __post_init__(self):
        validate_processing_targets(self.step_id, self.targets)


@dataclass(frozen=True)
class PreparedHamiltonHeaterShaker(PreparedActionResult):
    intent: HamiltonThermalHoldIntent | HamiltonOrbitalShakeIntent | HamiltonVortexIntent
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    configuration_revision: str
    mode: str
    tip_count: ClassVar[int] = 0


@dataclass(frozen=True)
class PreparedHamiltonIncubation(PreparedActionResult):
    intent: HamiltonThermalHoldIntent
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    configuration_revision: str
    mode: str
    tip_count: ClassVar[int] = 0


@dataclass(frozen=True)
class HamiltonMagneticIntent:
    step_id: str
    targets: tuple[ResolvedContainerRef, ...]
    duration_seconds: float = 0
    producer_step_id: str | None = None


@dataclass(frozen=True)
class PreparedHamiltonMagnetic(PreparedActionResult):
    intent: HamiltonMagneticIntent
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    configuration_revision: str
    mode: str = 'simulation'
    tip_count: ClassVar[int] = 0
