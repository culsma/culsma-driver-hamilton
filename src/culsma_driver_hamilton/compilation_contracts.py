"""Ports for dependency loading, pure HSL emission and artifact export."""

from pathlib import Path
from typing import Protocol
from collections.abc import Mapping
from .pipette_traverse import PipetteTraverse
from .operations import TransferPlan
from .models import MethodArtifact
from .transfer_models import HamiltonDeviceContext, HamiltonTransferPayload
from .compilation_models import HamiltonCompilationResult, HamiltonHslProfile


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
