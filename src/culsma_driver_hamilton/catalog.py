"""Load SDK-derived methods and the commissioned layout supplied by the workstation."""
from hashlib import sha256
from importlib.resources import files
import json
import os
from pathlib import Path
from .models import (HamiltonMethodRequest, PreparedHamiltonMethod, MethodArtifact,
    MethodEvidence, NativeActionRef, MethodPreparationError)


class BundledHamiltonMethodCatalog:
    def __init__(self):
        self.resources = files("culsma_driver_hamilton").joinpath("templates")
        self.entries = json.loads(self.resources.joinpath("catalog.json").read_text())

    def load(self, request: HamiltonMethodRequest) -> PreparedHamiltonMethod:
        if request.method_id not in self.entries:
            raise MethodPreparationError("HAM_METHOD_UNSUPPORTED", "Only pinned device-method IDs are supported")
        entry = self.entries[request.method_id]
        if request.environment_id != entry["environment_id"]:
            raise MethodPreparationError("HAM_ENVIRONMENT_UNSUPPORTED", "Method requires its recorded VANTAGE/VENUS environment")
        artifacts = []
        for spec in entry["artifacts"]:
            if spec["name"].endswith(".lay"):
                configured = os.environ.get("CULSMA_HAMILTON_HEAD96_LAYOUT_DIR")
                path = request.layout_path or (Path(configured) / spec["name"] if configured else None)
                if path is None:
                    raise MethodPreparationError("HAM_LAYOUT_REQUIRED", "Supply the commissioned layout " + spec["name"])
                try:
                    content = Path(path).read_bytes()
                except OSError as error:
                    raise MethodPreparationError("HAM_LAYOUT_REQUIRED", str(path)) from error
            else:
                content = self.resources.joinpath(request.method_id, spec["name"]).read_bytes()
            if sha256(content).hexdigest() != spec["sha256"]:
                raise MethodPreparationError("HAM_TEMPLATE_CHANGED", "Pinned template bytes changed: " + spec["name"])
            artifacts.append(MethodArtifact(spec["name"], spec["media_type"], content, spec["sha256"]))
        return PreparedHamiltonMethod(request.method_id, request.environment_id, entry["entrypoint"],
            tuple(artifacts), tuple(NativeActionRef(**a) for a in entry["actions"]),
            tuple(entry["external_requirements"]), MethodEvidence(**entry["prior_template_evidence"]))
