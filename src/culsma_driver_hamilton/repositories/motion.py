"""Persist driver dispatch state; authoritative station placement remains OS-owned."""
from copy import deepcopy
from importlib.resources import files
from pathlib import Path
from typing import Protocol
import json
import os
import tempfile


class HamiltonMotionStateRepositoryPort(Protocol):
    def load(self): ...
    def save(self, value): ...


class MemoryHamiltonMotionStateRepository:
    def __init__(self): self.value = None
    def load(self): return deepcopy(self.value)
    def save(self, value): self.value = deepcopy(value)


class FileHamiltonMotionStateRepository:
    def __init__(self, path): self.path = Path(path)

    def load(self):
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return None

    def save(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(descriptor, 'w') as stream:
                json.dump(value, stream, sort_keys=True, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            if os.name != 'nt':
                directory = os.open(self.path.parent, os.O_RDONLY)
                try: os.fsync(directory)
                finally: os.close(directory)
        finally:
            if os.path.exists(name): os.unlink(name)


class BundledHamiltonTransportRepository:
    def read(self):
        return files('culsma_driver_hamilton').joinpath('templates/hig_transport/records.json').read_bytes()
