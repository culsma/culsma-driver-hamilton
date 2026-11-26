import hashlib
import json
from pathlib import Path


class ArtifactRepository:
    def read_configuration(self, path: Path):
        return json.loads(path.read_text(encoding="utf-8"))

    def digest(self, path: Path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def is_file(self, path: Path):
        return path.is_file() and not path.is_symlink()

    def verify_method_file(self, directory, name, digest):
        path = directory / name
        return (all(not parent.is_symlink() for parent in (path, *path.parents))
                and path.resolve().is_relative_to(directory.resolve())
                and path.is_file() and self.digest(path) == digest)
