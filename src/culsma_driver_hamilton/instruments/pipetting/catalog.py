"""Select and authenticate the native pipetting implementation for a method."""
from hashlib import sha256
from importlib.resources import files
import json
from collections.abc import Iterable

from culsma_driver_hamilton.instruments.pipetting.compilation_contracts import PipettingCatalog
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError


class SdkPipettingCatalog:
    """Self-contained STAR 1 mL records taken from the pinned MIT SDK."""
    manifest_digest = "979dac4b5062b1696342c81705695e396862b098e2ca4e80578819e303c80403"

    def load(self) -> tuple[MethodArtifact, ...]:
        root = files(__package__).joinpath("sdk")
        raw = root.joinpath("provenance.json").read_bytes()
        if sha256(raw).hexdigest() != self.manifest_digest:
            raise MethodPreparationError("HAM_SDK_MANIFEST_CHANGED", "SDK manifest hash mismatch")
        artifacts = [MethodArtifact("pipetting_sdk/provenance.json", "application/json", raw, self.manifest_digest)]
        for entry in json.loads(raw)["files"]:
            data = root.joinpath(entry["name"]).read_bytes()
            digest = sha256(data).hexdigest()
            if digest != entry["sha256"]:
                raise MethodPreparationError("HAM_SDK_LIBRARY_CHANGED", entry["name"])
            artifacts.append(MethodArtifact("pipetting_sdk/" + entry["name"], "application/octet-stream", data, digest))
        return tuple(artifacts)


def select_pipetting_catalog(implementation: str) -> PipettingCatalog:
    if implementation == "venus_sdk":
        return SdkPipettingCatalog()
    raise MethodPreparationError("HAM_PIPETTING_BACKEND_INVALID", str(implementation))


def library_directory(names: Iterable[str]) -> str:
    names = set(names)
    if "pipetting_sdk/provenance.json" not in names or any(name.startswith("oem/") for name in names):
        raise MethodPreparationError("HAM_SDK_DEPENDENCY_MISSING", "Expected only the SDK pipetting library")
    return "pipetting_sdk"


def method_libraries(artifacts):
    directory = library_directory(a.name for a in artifacts)
    libraries = tuple(a for a in artifacts if a.name.startswith(directory + "/"))
    manifest = next(a for a in libraries if a.name == directory + "/provenance.json")
    entries = {entry["function"]: entry for entry in json.loads(manifest.content)["files"]
               if entry["name"].endswith(".hsl")}
    return directory, libraries, entries


TRAVERSE_HEADERS = ("HSLDevLib.hsl", "HSLSeqLib.hsl", "HSLStrLib.hsl", "HSLMthLib.hsl", "HSLErrLib.hsl")
LIVE_ASPIRATION_HEADERS = ("HSLDevLib.hsl", "HSLSeqLib.hsl", "HSLStrLib.hsl",
                           "HSLErrLib.hsl", "HSLMlStarStepReturnLib.hsl")


def method_includes(directory, filenames, monitoring):
    from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
    from culsma_driver_hamilton.instruments.pipetting.monitoring import AspirationMonitoring

    filenames = tuple(filenames)
    lines = [f'#include "{name}"' for name in TRAVERSE_HEADERS] if "MountedTraverse.hsl" in filenames else []
    if 'Channel_AdaptiveAspirate.hsl' in filenames:
        lines += [f'#include "{name}"' for name in ('HSLDevLib.hsl', 'HSLSeqLib.hsl',
                   'HSLStrLib.hsl', 'HSLErrLib.hsl') if f'#include "{name}"' not in lines]
        if not monitoring.enabled:
            lines.append('#include "HSLMlStarStepReturnLib.hsl"')
    if directory == "pipetting_sdk" and monitoring.aspiration == AspirationMonitoring.MAD_1000UL:
        lines.append("#define CULSMA_MAD_1000UL 1")
    lines.append("namespace CulsmaPipetting {")
    lines.extend("#include " + hsl_string(directory + "/" + name) for name in filenames)
    lines.append("}")
    return lines
