"""Bounded local byte access for offline trace review; no vendor execution."""

from pathlib import Path
from typing import Protocol

from ..models import MethodPreparationError


class HamiltonTraceRepositoryPort(Protocol):
    def read(self, path: Path) -> bytes: ...


class FileHamiltonTraceRepository:
    def __init__(self, max_bytes: int = 32 * 1024 * 1024):
        self.max_bytes = max_bytes

    def read(self, path: Path) -> bytes:
        with Path(path).open("rb") as stream:
            raw = stream.read(self.max_bytes + 1)
        if len(raw) > self.max_bytes:
            raise MethodPreparationError("HAM_TRACE_FILE_TOO_LARGE", str(path))
        return raw
