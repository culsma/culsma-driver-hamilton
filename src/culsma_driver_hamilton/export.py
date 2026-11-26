"""Own the offline method export use case; adapters call this once."""
from pathlib import Path
from typing import Protocol
from .contracts import HamiltonMethodPreparation
from .models import HamiltonMethodRequest, PreparedHamiltonMethod


class HamiltonMethodArtifactWriter(Protocol):
    def write(self, prepared: PreparedHamiltonMethod, output_directory: Path) -> Path:
        ...


class HamiltonMethodExportInteractor:
    def __init__(self, preparer: HamiltonMethodPreparation, writer: HamiltonMethodArtifactWriter):
        self.preparer = preparer
        self.writer = writer

    def execute(self, request: HamiltonMethodRequest, output_directory: Path) -> Path:
        prepared = self.preparer.prepare_method(request)
        return self.writer.write(prepared, output_directory)
