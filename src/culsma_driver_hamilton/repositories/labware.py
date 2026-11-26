"""Bounded reads of locally installed/provided vendor definitions, never a saved LAY."""
from importlib.resources import files
from pathlib import Path, PureWindowsPath
from typing import Protocol
from .clearance_labware import SOURCES, mounted_definition
from ..models import MethodPreparationError


class HamiltonLabwareRepositoryPort(Protocol):
    def read(self, relative_path: str) -> bytes: ...


class FileHamiltonLabwareRepository:
    def __init__(self, root: Path, max_bytes: int = 4 * 1024 * 1024):
        self.root, self.max_bytes = Path(root).resolve(), max_bytes

    def read(self, relative_path: str) -> bytes:
        path = PureWindowsPath(relative_path)
        if path.is_absolute() or path.drive or ".." in path.parts:
            raise MethodPreparationError("HAM_LAYOUT_DEFINITION_PATH", "Relative vendor definition required")
        target = self.root.joinpath(*path.parts).resolve()
        if not target.is_relative_to(self.root):
            raise MethodPreparationError("HAM_LAYOUT_DEFINITION_PATH", "Definition escapes labware directory")
        try:
            with target.open("rb") as stream:
                content = stream.read(self.max_bytes + 1)
        except OSError as error:
            raise MethodPreparationError("HAM_LAYOUT_DEFINITION_MISSING", relative_path) from error
        if len(content) > self.max_bytes:
            raise MethodPreparationError("HAM_LAYOUT_DEFINITION_TOO_LARGE", relative_path)
        return content


class BundledHamiltonLabwareRepository:
    """Own-definition overlay; all vendor paths still use the configured repository."""
    definitions = {
        str(PureWindowsPath(group.name, entry.name)): entry
        for group in files('culsma_driver_hamilton').joinpath('labware').iterdir() if group.is_dir()
        for entry in group.iterdir() if entry.name.endswith(('.rck', '.ctr'))
    }
    paths = frozenset(definitions) | SOURCES.keys()

    def __init__(self, vendor: HamiltonLabwareRepositoryPort):
        self.vendor = vendor

    def read(self, relative_path):
        if relative_path in SOURCES:
            return mounted_definition(relative_path, self.vendor.read(SOURCES[relative_path][0]))
        entry = self.definitions.get(relative_path)
        if entry is None:
            return self.vendor.read(relative_path)
        return entry.read_bytes()
