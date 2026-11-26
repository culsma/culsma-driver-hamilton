"""Filesystem persistence for independent loadouts, state and attempt records."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import threading
from weakref import WeakValueDictionary
from hashlib import sha256
from typing import ContextManager, Protocol

from ..models import MethodArtifact
from .models import SimulationError


class HamiltonSimulationRepositoryPort(Protocol):
    def lock(self) -> ContextManager: ...
    def read_loadout(self, path: Path) -> dict: ...
    def read_artifacts(self, directory: Path) -> tuple[MethodArtifact, ...]: ...
    def load(self) -> dict | None: ...
    def save(self, value: dict) -> None: ...


class FileHamiltonSimulationRepository:
    process_locks = WeakValueDictionary()
    registry_lock = threading.Lock()

    def __init__(self, directory):
        self.directory = Path(directory)
        with self.registry_lock:
            key = str(self.directory.resolve())
            mutex = self.process_locks.get(key)
            if mutex is None:
                mutex = threading.RLock()
                self.process_locks[key] = mutex
            self.process_lock = mutex

    @contextmanager
    def lock(self):
        # Serialize this process's inventory reads and preparations before using
        # the durable lock. External/stale locks still fail closed unchanged.
        if not self.process_lock.acquire(timeout=5):
            raise SimulationError("HAM_LOCAL_WORKSPACE_LOCKED")
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / "simulation.lock"
            try:
                stream = path.open("x")
            except FileExistsError as error:
                raise SimulationError("HAM_LOCAL_WORKSPACE_LOCKED") from error
            try:
                with stream:
                    yield
            finally:
                path.unlink()
        finally:
            self.process_lock.release()

    def read_loadout(self, path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def read_artifacts(self, directory):
        root = Path(directory)
        if root.is_symlink() or any(p.is_symlink() for p in root.parents):
            raise SimulationError('HAM_LOCAL_ARTIFACT_SYMLINK')
        artifacts, size = [], 0
        for path in sorted(root.rglob('*')):
            if path.is_symlink():
                raise SimulationError('HAM_LOCAL_ARTIFACT_SYMLINK')
            if path.is_file():
                size += path.stat().st_size
                if len(artifacts) >= 128 or size > 32*1024*1024:
                    raise SimulationError('HAM_LOCAL_BUNDLE_TOO_LARGE')
                content = path.read_bytes()
                artifacts.append(MethodArtifact(path.relative_to(root).as_posix(), 'application/octet-stream',
                                                content, sha256(content).hexdigest()))
        return tuple(artifacts)

    def read_bytes(self, path):
        return Path(path).read_bytes()

    def load(self):
        try:
            return json.loads((self.directory / "simulation.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def save(self, value):
        payload = json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"
        descriptor, name = tempfile.mkstemp(prefix=".state-", dir=self.directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.directory / "simulation.json")
        finally:
            if os.path.exists(name):
                os.unlink(name)
