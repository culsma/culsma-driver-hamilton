"""Hamilton-owned resolved-transfer compilation types, not whole-language ABI."""

from __future__ import annotations
from dataclasses import dataclass
from culsma_driver_hamilton.action_results import HamiltonModuleReport, ModuleReportCollection
from typing import TYPE_CHECKING, Literal
from .tips.models import TipDisposal
from culsma.common.source import Span
from culsma_driver_hamilton.operations import TransferIntent, TransferPlan
from culsma_driver_hamilton.models import MethodArtifact
from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse
from culsma_driver_hamilton.instruments.pipetting.monitoring import PipettingMonitoring
from culsma_driver_hamilton.instruments.pipetting.models import (
    HamiltonDeviceContext,
    HamiltonLiquidPosition,
    HamiltonTransferPayload,
    HamiltonTransferStroke,
)


if TYPE_CHECKING:
    from culsma_driver_hamilton.instruments.pipetting.head_selection import Head96Capability


@dataclass(frozen=True)
class HamiltonHslProfile:
    environment_id: str
    channel_id: str
    channel_index: int
    layout: MethodArtifact
    tip_resource_id: str
    tip_positions: tuple[HamiltonLiquidPosition, ...]
    waste_position: HamiltonLiquidPosition
    aspiration_height_mm: float
    dispense_height_mm: float
    channel_use: int
    dispense_mode: int
    resources: tuple[MethodArtifact, ...] = ()
    layout_contract: HamiltonLayoutContract | None = None
    monitoring: PipettingMonitoring = PipettingMonitoring()
    mix_with_dispense_tip: bool = False
    pipette_traverse: PipetteTraverse | None = None
    channel_batches: tuple = ()
    head96: Head96Capability | None = None
    available_channels: tuple = ()
    position_coordinates: tuple = ()
    channel_pitch_mm: float = 9.0
    shared_liquid_labwares: tuple[str, ...] = ()
    tip_disposal: TipDisposal = TipDisposal.DISCARD

    def __post_init__(self):
        object.__setattr__(self, 'tip_disposal', TipDisposal.parse(self.tip_disposal))


@dataclass(frozen=True)
class HamiltonActionSourceMapping:
    step_id: str
    span: Span | None
    aliquot_index: int
    stroke_id: str
    native_action: str
    hsl_line: int
    function_name: str
    library: str
    record_guid: str
    volume_uL: float
    tip_index: int
    channel_index: int = 1
    purpose: str = "transfer"


@dataclass(frozen=True)
class HamiltonCompilationResult(ModuleReportCollection):
    entrypoint: str
    environment_id: str
    artifacts: tuple[MethodArtifact, ...]
    plans: tuple[TransferPlan[HamiltonTransferPayload], ...]
    source_mapping: tuple[HamiltonActionSourceMapping, ...]
    final_planning_context: HamiltonDeviceContext
    profile: HamiltonHslProfile
    fragments: tuple[HamiltonTransferFragment, ...] = ()
    preparation_fragments: tuple[HamiltonTransferFragment, ...] = ()
    reports: tuple[HamiltonModuleReport, ...] = ()
    # Status is derived by manifest construction; callers cannot assert execution here.

@dataclass(frozen=True)
class HamiltonTransferCompilationRequest:
    transfers: tuple[TransferIntent, ...]
    context: HamiltonDeviceContext
    profile: HamiltonHslProfile


@dataclass(frozen=True)
class HamiltonCallArgument:
    name: str
    value: str | int | float
    kind: Literal["reference", "string", "number"]
    origin: str


@dataclass(frozen=True)
class HamiltonDeviceAction:
    native_action: str
    function_name: str
    stroke: HamiltonTransferStroke
    stroke_index: int
    arguments: tuple[HamiltonCallArgument, ...]
    channel_index: int = 1
    source_members: tuple = ()  # (step_id, span, stroke_id, aliquot_index)
    main_volume_uL: float | None = None
    report_fields: tuple[tuple[str, object], ...] = ()

    @property
    def native_volume_uL(self):
        return self.stroke.volume_uL if self.main_volume_uL is None else self.main_volume_uL


@dataclass(frozen=True)
class HamiltonTransferFragment:
    plan: TransferPlan[HamiltonTransferPayload]
    actions: tuple[HamiltonDeviceAction, ...]
    required_functions: tuple[str, ...]
    sequences: tuple[HamiltonSequenceBinding, ...]
    volume_arrays: tuple[HamiltonVolumeArray, ...]
    pipette_traverse: PipetteTraverse | None = None


@dataclass(frozen=True)
class HamiltonSequenceBinding:
    symbol: str
    stroke_index: int
    position: HamiltonLiquidPosition
    origin: str


@dataclass(frozen=True)
class HamiltonVolumeArray:
    symbol: str
    stroke_index: int
    values_uL: tuple[float, ...]


@dataclass(frozen=True)
class HamiltonLayoutObject:
    labware_id: str
    positions: tuple[str, ...]
    definition_path: str | None = None


@dataclass(frozen=True)
class HamiltonLayoutContract:
    layout_sha256: str
    objects: tuple[HamiltonLayoutObject, ...]


@dataclass(frozen=True)
class HamiltonEnvironmentConfiguration:
    context: HamiltonDeviceContext
    profile: HamiltonHslProfile


@dataclass(frozen=True)
class HamiltonArtifactSpec:
    name: str
    sha256: str
