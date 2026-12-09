"""Read unchanged environment artifact bytes; no configuration decisions."""
from hashlib import sha256
from pathlib import Path
from typing import Protocol
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonArtifactSpec
from ..models import MethodArtifact, MethodPreparationError


class HamiltonEnvironmentArtifactRepository(Protocol):
    def load(self, specs: tuple[HamiltonArtifactSpec, ...]) -> tuple[MethodArtifact, ...]: ...


class FileHamiltonEnvironmentArtifactRepository:
    def __init__(self, directory: Path):
        self.directory = Path(directory).resolve()

    def load(self, specs: tuple[HamiltonArtifactSpec, ...]) -> tuple[MethodArtifact, ...]:
        artifacts = []
        for spec in specs:
            target = (self.directory / spec.name).resolve()
            if target.parent != self.directory:
                raise MethodPreparationError("HAM_ENV_ARTIFACT_PATH", "Artifact must be inside the environment directory")
            try:
                content = target.read_bytes()
            except OSError as error:
                raise MethodPreparationError("HAM_ENV_ARTIFACT_MISSING", spec.name) from error
            artifacts.append(MethodArtifact(spec.name, "application/octet-stream", content, sha256(content).hexdigest()))
        return tuple(artifacts)
