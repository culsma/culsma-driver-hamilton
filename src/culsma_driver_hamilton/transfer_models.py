"""Immutable Hamilton device planning data; no native-call or execution claim."""

from dataclasses import dataclass
from math import isfinite
from .aspiration.selection import Decision
from .operations import ResolvedContainerRef


@dataclass(frozen=True)
class HamiltonLiquidPosition:
    labware_id: str
    position: str

    def __post_init__(self) -> None:
        if not self.labware_id.strip() or not self.position.strip():
            raise ValueError("labware_id and position are required")


@dataclass(frozen=True)
class HamiltonContainerBinding:
    reference: ResolvedContainerRef
    position: HamiltonLiquidPosition

    def __post_init__(self) -> None:
        if not isinstance(self.reference, ResolvedContainerRef) or not isinstance(
            self.position, HamiltonLiquidPosition
        ):
            raise TypeError("binding requires a typed reference and Hamilton position")


@dataclass(frozen=True)
class HamiltonDeviceContext:
    environment_id: str
    bindings: tuple[HamiltonContainerBinding, ...]
    channel_id: str
    min_volume_uL: float
    max_volume_uL: float
    liquid_class: str
    tip_resource_id: str
    tip_capacity: int
    next_tip_index: int = 0
    volume_resolution_uL: float | None = None

    def __post_init__(self) -> None:
        for value in (
            self.environment_id,
            self.channel_id,
            self.liquid_class,
            self.tip_resource_id,
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    "environment, channel, liquid class and tip resource are required"
                )
        if not isinstance(self.bindings, tuple) or not all(
            isinstance(b, HamiltonContainerBinding) for b in self.bindings
        ):
            raise TypeError("bindings must be a tuple of HamiltonContainerBinding")
        identities = [b.reference for b in self.bindings]
        positions = [b.position for b in self.bindings]
        if len(set(identities)) != len(identities) or len(set(positions)) != len(
            positions
        ):
            raise ValueError("container bindings must be unambiguous and injective")
        for value in (self.min_volume_uL, self.max_volume_uL):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value <= 0
            ):
                raise ValueError("channel volumes must be positive and finite")
        if self.volume_resolution_uL is not None:
            if (
                isinstance(self.volume_resolution_uL, bool)
                or not isinstance(self.volume_resolution_uL, (int, float))
                or not isfinite(self.volume_resolution_uL)
                or self.volume_resolution_uL <= 0
            ):
                raise ValueError("volume_resolution_uL must be positive and finite")
        if self.min_volume_uL > self.max_volume_uL:
            raise ValueError("channel volume range is inverted")
        if (
            any(
                isinstance(v, bool) or not isinstance(v, int)
                for v in (self.tip_capacity, self.next_tip_index)
            )
            or not 0 <= self.next_tip_index <= self.tip_capacity
        ):
            raise ValueError("tip planning cursor is outside declared stock")


@dataclass(frozen=True)
class HamiltonTransferStroke:
    action_id: str
    aliquot_index: int
    source: HamiltonLiquidPosition
    target: HamiltonLiquidPosition
    volume_uL: float
    tip_index: int
    pickup: bool = True
    eject: bool = True
    aspiration: Decision | None = None
    liquid_class: str | None = None
    liquid_method_basis: str | None = None

    def native_actions(self):
        actions = ['aspirate', 'dispense']
        if self.pickup:
            actions.insert(0, 'tip_pickup')
        if self.eject:
            actions.append('tip_eject')
        return actions


@dataclass(frozen=True)
class HamiltonTransferConstraintResolution:
    requirement: str
    status: str
    method: str
    limitation: str


@dataclass(frozen=True)
class HamiltonTransferPayload:
    planning_context: HamiltonDeviceContext
    strokes: tuple[HamiltonTransferStroke, ...]
    tip_policy: str = "fresh_per_stroke"
    physical_execution_supported: bool = False
    native_lowering_requirement: str = (
        "validated Hamilton aspiration/dispense API and HSL emitter"
    )
    constraint_resolutions: tuple[HamiltonTransferConstraintResolution, ...] = ()
