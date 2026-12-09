"""Ports for dependency loading, pure HSL emission and artifact export."""

from pathlib import Path
from typing import Protocol
from collections.abc import Mapping
from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse
from culsma_driver_hamilton.operations import TransferPlan
from culsma_driver_hamilton.models import MethodArtifact
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonDeviceContext, HamiltonTransferPayload
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonCompilationResult, HamiltonHslProfile


class PipettingCatalog(Protocol):
    def load(self) -> tuple[MethodArtifact, ...]: ...


class HamiltonHslEmission(Protocol):
    def emit(
        self,
        plans: tuple[TransferPlan[HamiltonTransferPayload], ...],
        profile: HamiltonHslProfile,
        libraries: tuple[MethodArtifact, ...],
        final_context: HamiltonDeviceContext,
        traverses: Mapping[str, PipetteTraverse] | None = None,
    ) -> HamiltonCompilationResult: ...


class HamiltonCompilationOutput(Protocol):
    def write(
        self, result: HamiltonCompilationResult, output_directory: Path
    ) -> Path: ...
