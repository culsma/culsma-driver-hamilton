"""Export one method bundle; no hardware submission or core material-state changes."""
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import tempfile
from .models import PreparedHamiltonMethod, MethodPreparationError
from .preparation import validate_method


def build_manifest(prepared: PreparedHamiltonMethod) -> dict:
    validate_method(prepared)
    return {"schema": "hamilton_device_method_bundle_v1", "method_id": prepared.method_id,
        "environment_id": prepared.environment_id, "entrypoint": prepared.entrypoint,
        "status": prepared.status, "current_execution": prepared.current_execution,
        "final_pose": prepared.final_pose, "scope": "device_method_fixture",
        "culsma_source_mapping": None, "vendor_validation": "not_performed_for_export",
        "external_requirements_verification": "not_performed",
        "external_requirements": list(prepared.external_requirements),
        "prior_template_evidence": asdict(prepared.prior_template_evidence),
        "native_actions": [asdict(a) for a in prepared.actions],
        "artifacts": [{"path": a.name, "sha256": a.sha256, "media_type": a.media_type,
                       "size_bytes": len(a.content)} for a in prepared.artifacts]}


class HamiltonArtifactWriter:
    def write(self, prepared: PreparedHamiltonMethod, output_directory: Path) -> Path:
        manifest = build_manifest(prepared)
        destination = Path(output_directory)
        if destination.exists():
            raise MethodPreparationError("HAM_OUTPUT_EXISTS", "Output directory must not already exist")
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".hamilton-bundle-", dir=destination.parent))
        try:
            for artifact in prepared.artifacts:
                (staging / artifact.name).write_bytes(artifact.content)
            (staging / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
            # Reserve destination without replacing another caller's output.
            destination.mkdir()
            try:
                for item in staging.iterdir():
                    shutil.move(str(item), str(destination / item.name))
            except Exception:
                shutil.rmtree(destination)
                raise
        finally:
            shutil.rmtree(staging)
        return destination / "manifest.json"
