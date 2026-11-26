"""Private store for generated VENUS method bundles."""
import hashlib
import json
from pathlib import Path
import re
import tempfile

from ..models import VenusExecutionError


def generated_method_name(value):
    return isinstance(value, str) and re.fullmatch(
        r"os-(transfer|centrifuge|thermal_hold|orbital_shake|labware_move|execution_batch|native_maintenance)-[0-9a-f]{24}", value
    ) is not None


def generated_artifact_name(name):
    return (isinstance(name, str) and all(
        re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]*", part)
        and not part.endswith((".", " "))
        and part.split(".")[0].upper() not in {
            "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))
        }
        for part in name.split("/")
    ))


class GeneratedMethodRepository:
    def __init__(self, root):
        self.root = Path(root).absolute()

    def directory(self, method_id):
        if not generated_method_name(method_id):
            raise VenusExecutionError("METHOD_NOT_REGISTERED", 404)
        return self.checked_path(self.root / method_id)

    def checked_path(self, directory):
        if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
               for p in (directory, *directory.parents)):
            raise VenusExecutionError("METHOD_PATH_INVALID", 400)
        return directory

    def read(self, method_id):
        path = self.directory(method_id) / "manifest.json"
        try:
            if path.is_symlink():
                raise VenusExecutionError("METHOD_PATH_INVALID", 400)
            with path.open("rb") as stream:
                data = stream.read(65537)
        except FileNotFoundError:
            raise VenusExecutionError("METHOD_NOT_REGISTERED", 404) from None
        if len(data) > 65536:
            raise VenusExecutionError("METHOD_MANIFEST_INVALID", 400)
        try:
            value = json.loads(data)
        except (ValueError, UnicodeError):
            raise VenusExecutionError("METHOD_MANIFEST_INVALID", 400) from None
        if (not isinstance(value, dict) or set(value) != {"entrypoint", "files", "mode"}
                or value["mode"] not in ("physical", "simulation")
                or not isinstance(value["files"], dict)
                or not all(generated_artifact_name(name) for name in value["files"])):
            raise VenusExecutionError("METHOD_MANIFEST_INVALID", 400)
        identity = {key: value[key] for key in ("entrypoint", "files")}
        if value["mode"] == "physical":
            identity["mode"] = "physical"
        suffix = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
        if not method_id.endswith("-" + suffix):
            raise VenusExecutionError("BUNDLE_IDENTITY_MISMATCH")
        return value

    def publish(self, method_id, mode, entrypoint, artifacts):
        directory = self.directory(method_id)
        files = {item.name: item.sha256 for item in artifacts}
        if (len({name.casefold() for name in files}) != len(artifacts)
                or not all(generated_artifact_name(name) for name in files)
                or "manifest.json" in {name.casefold() for name in files}):
            raise VenusExecutionError("METHOD_FILE_INVALID", 400)
        value = {"entrypoint": entrypoint, "files": files, "mode": mode}
        if not directory.exists():
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".generated-", dir=self.root) as temporary:
                staging = Path(temporary) / "bundle"
                staging.mkdir(mode=0o700)
                for item in artifacts:
                    if hashlib.sha256(item.content).hexdigest() != item.sha256:
                        raise VenusExecutionError("METHOD_FILE_IDENTITY_MISMATCH")
                    path = staging / item.name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as stream:
                        stream.write(item.content)
                (staging / "manifest.json").write_text(json.dumps(value), encoding="utf-8")
                try:
                    staging.rename(directory)
                except OSError:
                    if not directory.is_dir():
                        raise
        if self.read(method_id) != value:
            raise VenusExecutionError("BUNDLE_IDENTITY_MISMATCH")
