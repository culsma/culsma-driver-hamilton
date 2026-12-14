"""Ports for dependency loading, pure action emission and artifact export."""

from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from collections.abc import Mapping
from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse
from culsma_driver_hamilton.operations import TransferPlan
from culsma_driver_hamilton.models import MethodArtifact
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonDeviceContext, HamiltonTransferPayload
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonCompilationResult, HamiltonHslProfile


if TYPE_CHECKING:
    from .action_modules import PipettingActionModules


class PipettingCatalog(Protocol):
    def load(self) -> tuple[MethodArtifact, ...]: ...


class HamiltonActionEmission(Protocol):
    @property
    def action_modules(self) -> "PipettingActionModules": ...

    def emit(
        self,
        plans: tuple[TransferPlan[HamiltonTransferPayload], ...],
        profile: HamiltonHslProfile,
        libraries: tuple[MethodArtifact, ...],
        final_context: HamiltonDeviceContext,
        traverses: Mapping[str, PipetteTraverse] | None = None,
    ) -> HamiltonCompilationResult: ...


HamiltonHslEmission = HamiltonActionEmission


class HamiltonCompilationOutput(Protocol):
    def write(
        self, result: HamiltonCompilationResult, output_directory: Path
    ) -> Path: ...


# Compatibility import; the contract belongs to the whole driver.
from culsma_driver_hamilton.action_results import PreparationReportSource
