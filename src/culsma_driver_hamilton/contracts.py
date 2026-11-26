"""Backend-local preparation ports; optional Culsma target compiler is not implemented."""
from typing import Protocol
from .models import HamiltonMethodRequest, PreparedHamiltonMethod


class HamiltonMethodCatalog(Protocol):
    def load(self, request: HamiltonMethodRequest) -> PreparedHamiltonMethod:
        """Load an exact pinned method; reject unsupported requests and modified files."""
        ...


class HamiltonMethodPreparation(Protocol):
    def prepare_method(self, request: HamiltonMethodRequest) -> PreparedHamiltonMethod:
        """Validate a complete local artifact set without device calls or execution evidence."""
        ...
