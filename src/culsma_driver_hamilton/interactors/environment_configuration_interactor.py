"""Load explicit execution configuration; core-issued references arrive separately."""
import json
import re
from pathlib import PurePosixPath
from culsma_driver_hamilton.instruments.pipetting.compilation_models import (HamiltonArtifactSpec, HamiltonEnvironmentConfiguration,
    HamiltonHslProfile, HamiltonLayoutContract, HamiltonLayoutObject)
from culsma_driver_hamilton.instruments.pipetting.compiler import validate_profile
from culsma_driver_hamilton.instruments.pipetting.monitoring import PipettingMonitoring
from ..models import MethodPreparationError
from ..repositories.environment import HamiltonEnvironmentArtifactRepository
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonContainerBinding, HamiltonDeviceContext, HamiltonLiquidPosition


def require_config_fields(value, required: set[str], location: str) -> dict:
    if not isinstance(value, dict) or set(value) != required:
        raise MethodPreparationError("HAM_ENV_CONFIG_FIELDS", location + " requires exactly " + ", ".join(sorted(required)))
    return value


def parse_artifact_spec(value, suffix: str) -> HamiltonArtifactSpec:
    obj = require_config_fields(value, {"name", "sha256"}, "artifact")
    name, digest = obj["name"], obj["sha256"]
    if (not isinstance(name, str) or PurePosixPath(name).name != name or not name.endswith(suffix)
            or any(c in name for c in ('\\', '"', '\r', '\n', '\x00'))):
        raise MethodPreparationError("HAM_ENV_ARTIFACT_PATH", "Simple artifact filename required")
    if not name.isascii():
        raise MethodPreparationError("HAM_ENV_ARTIFACT_PATH", "ASCII artifact filename required")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise MethodPreparationError("HAM_ENV_ARTIFACT_HASH", "Explicit lowercase SHA256 required")
    return HamiltonArtifactSpec(name, digest)


def parse_config_position(value) -> HamiltonLiquidPosition:
    obj = require_config_fields(value, {"labware_id", "position"}, "position")
    if not all(isinstance(obj[k], str) and obj[k].strip() for k in obj):
        raise MethodPreparationError("HAM_ENV_POSITION_INVALID", "Explicit string IDs required; no index conversion")
    return HamiltonLiquidPosition(obj["labware_id"], obj["position"])


def reject_duplicate_config_keys(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise MethodPreparationError("HAM_ENV_CONFIG_FIELDS", "Duplicate JSON key: " + key)
        value[key] = item
    return value


class HamiltonEnvironmentConfigurationInteractor:
    def __init__(self, repository: HamiltonEnvironmentArtifactRepository):
        self.repository = repository

    def execute(self, config_json: str, bindings: tuple[HamiltonContainerBinding, ...]) -> HamiltonEnvironmentConfiguration:
        """Bindings contain authoritative typed references, never author-name lookups."""
        try:
            value = json.loads(config_json, object_pairs_hook=reject_duplicate_config_keys)
        except MethodPreparationError:
            raise
        except (ValueError, TypeError) as error:
            raise MethodPreparationError("HAM_ENV_CONFIG_INVALID", "Invalid JSON") from error
        obj = require_config_fields(value, {"schema", "environment_id", "layout", "resources",
            "layout_objects", "channel", "liquid_class", "tips", "waste", "pipetting"}, "environment")
        if obj["schema"] != "hamilton_environment_v1":
            raise MethodPreparationError("HAM_ENV_SCHEMA_UNSUPPORTED", "Unsupported environment schema")
        channel = require_config_fields(obj["channel"], {"id", "index", "min_volume_uL", "max_volume_uL", "volume_resolution_uL"}, "channel")
        tips = require_config_fields(obj["tips"], {"resource_id", "positions", "next_tip_index"}, "tips")
        pipetting = require_config_fields(obj["pipetting"], {"aspiration_height_mm", "dispense_height_mm", "channel_use", "dispense_mode"} | ({"monitoring", "mix_with_dispense_tip"}.intersection(obj["pipetting"]) if isinstance(obj["pipetting"], dict) else set()), "pipetting")
        for key, value in (("resources", obj["resources"]), ("layout_objects", obj["layout_objects"]), ("tips.positions", tips["positions"])):
            if not isinstance(value, list):
                raise MethodPreparationError("HAM_ENV_CONFIG_FIELDS", key + " must be an array")
        layout = parse_artifact_spec(obj["layout"], ".lay")
        specs = (layout, *(parse_artifact_spec(v, ".res") for v in obj["resources"]))
        if len({s.name for s in specs}) != len(specs):
            raise MethodPreparationError("HAM_ENV_CONFIG_FIELDS", "Duplicate artifact names")
        objects = []
        for declaration in obj["layout_objects"]:
            item = require_config_fields(declaration, {"labware_id", "positions", "definition_path"}, "layout_object")
            if not isinstance(item["positions"], list):
                raise MethodPreparationError("HAM_ENV_CONFIG_FIELDS", "positions must be an array")
            objects.append(HamiltonLayoutObject(item["labware_id"], tuple(item["positions"]), item["definition_path"]))
        tip_positions = tuple(parse_config_position(p) for p in tips["positions"])
        waste = parse_config_position(obj["waste"])
        artifacts = self.repository.load(specs)
        if len(artifacts) != len(specs) or any(a.name != s.name or a.sha256 != s.sha256 for a, s in zip(artifacts, specs)):
            raise MethodPreparationError("HAM_ENV_ARTIFACT_CHANGED", "Environment artifact differs from pinned configuration")
        try:
            context = HamiltonDeviceContext(obj["environment_id"], bindings, channel["id"],
                channel["min_volume_uL"], channel["max_volume_uL"], obj["liquid_class"],
                tips["resource_id"], len(tip_positions), tips["next_tip_index"], channel["volume_resolution_uL"])
        except (ValueError, TypeError) as error:
            raise MethodPreparationError("HAM_ENV_CONFIG_INVALID", str(error)) from error
        profile = HamiltonHslProfile(context.environment_id, context.channel_id, channel["index"], artifacts[0],
            context.tip_resource_id, tip_positions, waste, pipetting["aspiration_height_mm"], pipetting["dispense_height_mm"],
            pipetting["channel_use"], pipetting["dispense_mode"], artifacts[1:], HamiltonLayoutContract(layout.sha256, tuple(objects)), PipettingMonitoring.parse(pipetting.get("monitoring")), pipetting.get("mix_with_dispense_tip", False))
        validate_profile(context, profile)
        return HamiltonEnvironmentConfiguration(context, profile)
