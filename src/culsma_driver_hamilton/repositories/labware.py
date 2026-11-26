"""Product-owned geometry. Explicit file reads are only for import/debug tools."""
from importlib.resources import files
from pathlib import Path, PureWindowsPath
from typing import Protocol
from .station_labware import definition_path
from ..labware_profiles.catalogue import LabwareProfiles
from ..models import MethodPreparationError


class HamiltonLabwareRepositoryPort(Protocol):
    def read(self, relative_path: str) -> bytes: ...


class FileHamiltonLabwareRepository:
    def __init__(self, root: Path, max_bytes: int = 4 * 1024 * 1024):
        self.root, self.max_bytes = Path(root).resolve(), max_bytes

    def read(self, relative_path: str) -> bytes:
        try:
            target = definition_path(self.root, relative_path)
        except ValueError as error:
            raise MethodPreparationError("HAM_LAYOUT_DEFINITION_PATH", str(error)) from error
        try:
            with target.open("rb") as stream:
                content = stream.read(self.max_bytes + 1)
        except OSError as error:
            raise MethodPreparationError("HAM_LAYOUT_DEFINITION_MISSING", relative_path) from error
        if len(content) > self.max_bytes:
            raise MethodPreparationError("HAM_LAYOUT_DEFINITION_TOO_LARGE", relative_path)
        return content


class BundledHamiltonLabwareRepository:
    """Resolve profiles without falling back to any installed vendor directory."""
    definitions = {
        str(PureWindowsPath(group.name, entry.name)): entry
        for group in files('culsma_driver_hamilton').joinpath('labware').iterdir() if group.is_dir()
        for entry in group.iterdir() if entry.name.endswith(('.rck', '.ctr'))
    }
    paths = frozenset(definitions) | LabwareProfiles().index['legacy_aliases'].keys()

    def __init__(self, vendor=None):
        # Retained argument for callers migrating from the old overlay API.
        # It is deliberately never read, even for unknown model identities.
        self.profiles = LabwareProfiles()

    def read(self, relative_path):
        entry = self.definitions.get(relative_path)
        if entry is None:
            try:
                return self.profiles.read(relative_path)
            except KeyError as error:
                raise MethodPreparationError('HAM_LAYOUT_DEFINITION_MISSING',
                    f'No product geometry profile: {relative_path}') from error
        return entry.read_bytes()

    def matches(self, path, actual, expected):
        return self.profiles.matches(path, actual, expected)
