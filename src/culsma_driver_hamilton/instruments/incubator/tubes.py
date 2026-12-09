"""Prepare a tube-holder round trip for the local Cytomat model."""
from hashlib import sha256
from math import isfinite
import json

from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.processing_models import PreparedHamiltonIncubation
from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor


ENTRYPOINT = "cytomat_tube_local.json"
MAXIMUM_HOLD_SECONDS = 72 * 3600


class HamiltonCytomatTubeConfigurationInteractor:
    def validate(self, configuration):
        settings = configuration.get("processing", {}).get("cytomat_tubes")
        if settings is None:
            return None
        if isinstance(settings, dict):
            settings = HamiltonProcessingLabwareInteractor().resolve(
                configuration, settings, 'HAM_CYTOMAT_TUBE_HOLDER_INVALID', tubes=True)
        if (configuration.get("execution_strategy", "stepwise") != "stepwise"
                or not isinstance(settings, dict)
                or set(settings) != {"module_id", "labware", "holder_positions"}
                or not isinstance(settings["module_id"], str) or not settings["module_id"]
                or not isinstance(settings["holder_positions"], list)
                or not settings["holder_positions"]
                or any(not isinstance(group, list) or not group or
                       any(not isinstance(well, str) for well in group)
                       for group in settings["holder_positions"])):
            raise MethodPreparationError("HAM_CYTOMAT_TUBE_CONFIGURATION_INVALID", "Local stepwise tube-holder fixture required")
        positions = [well for group in settings["holder_positions"] for well in group]
        owner = HamiltonProcessingLabwareInteractor()
        from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
        for model in owner.compatible_models(configuration, configuration['processing']['cytomat_tubes'],
                'HAM_CYTOMAT_TUBE_HOLDER_INVALID', tubes=True):
            owner.require_model_positions(HamiltonDeviceLayoutInteractor.models[model], positions, 'HAM_CYTOMAT_TUBE_HOLDER_INVALID')
        for labware in settings['labware']:
            HamiltonProcessingLabwareInteractor().require_tube_positions(
                configuration, labware, positions, "HAM_CYTOMAT_TUBE_HOLDER_INVALID")
        return settings

    def capabilities(self, configuration):
        settings = self.validate(configuration)
        if settings is None:
            return {}
        return {"thermal_hold": {settings["module_id"]: {
            "labware": settings['labware'], "instrument_kind": "incubator",
            "holders_per_round": 1, "exposure_groups": {name: settings["holder_positions"] for name in settings['labware']},
            "temperature_range_celsius": [22, 50],
            "maximum_hold_seconds": MAXIMUM_HOLD_SECONDS,
            "environment_conditions": {name: {"unit": "%", "minimum": 0, "maximum": 100}
                                       for name in ("co2", "o2", "humidity")},
            "supported_modes": ["simulation"], "simulation_fidelity": "local_model_only",
        }}}


class HamiltonCytomatTubeInteractor:
    def __init__(self, configuration, revision, backend):
        self.settings = HamiltonCytomatTubeConfigurationInteractor().validate(configuration)
        self.revision = revision
        self.backend = backend

    def matches(self, labwares):
        return self.settings is not None and len(labwares) == 1 and labwares <= set(self.settings['labware'])

    def prepare(self, intent, bindings):
        if self.settings is not None and not getattr(self.backend, "supports_local_cytomat_tubes", False):
            raise MethodPreparationError("HAM_CYTOMAT_TUBE_LOCAL_ONLY", "Tube-holder fixtures require the local simulator")

        if self.settings is None:
            raise MethodPreparationError('HAM_CYTOMAT_TUBE_NOT_CONFIGURED', 'No tube incubator is configured')
        labware = HamiltonProcessingLabwareInteractor().select(
            intent.targets, bindings, self.settings['labware'], 'HAM_CYTOMAT_TUBE_SCOPE_UNSUPPORTED')
        targets = {target.container_id for target in intent.targets}
        wells = {binding.well for binding in bindings
                 if binding.reference.container_id in targets and binding.labware == labware}
        if (len(wells) != len(targets) or not any(wells == set(group) for group in self.settings["holder_positions"])
                or any(binding.labware == labware and binding.well in wells
                       and binding.reference.container_id not in targets for binding in bindings)):
            raise MethodPreparationError("HAM_CYTOMAT_TUBE_SCOPE_UNSUPPORTED", "Targets must match one declared tube holder")
        environment = {}
        for condition in intent.environment_conditions:
            if (condition.name not in ("co2", "o2", "humidity") or condition.name in environment
                    or condition.unit != "%" or type(condition.value) not in (int, float)
                    or not isfinite(condition.value) or not 0 <= condition.value <= 100):
                raise MethodPreparationError("HAM_CYTOMAT_TUBE_ENVIRONMENT_UNSUPPORTED", "Invalid declared environment")
            environment[condition.name] = condition.value
        if (type(intent.temperature_celsius) not in (int, float)
                or not isfinite(intent.temperature_celsius) or not 22 <= intent.temperature_celsius <= 50
                or type(intent.duration_seconds) not in (int, float)
                or not isfinite(intent.duration_seconds) or not 0 < intent.duration_seconds <= MAXIMUM_HOLD_SECONDS):
            raise MethodPreparationError("HAM_CYTOMAT_TUBE_ENVIRONMENT_UNSUPPORTED", "Local tube model supports 22–50 C holds up to 72 hours")
        request = {"schema": "hamilton_local_cytomat_tube_v2", "labware": labware, "wells": sorted(wells),
                   "temperature_celsius": intent.temperature_celsius, "seconds": intent.duration_seconds,
                   "environment": environment}
        content = json.dumps(request, sort_keys=True, allow_nan=False).encode()
        artifact = MethodArtifact(ENTRYPOINT, "application/json", content, sha256(content).hexdigest())
        report = {"entrypoint": ENTRYPOINT, "operation_kind": "thermal_hold", "module_id": self.settings["module_id"],
                  "request": request, "supported_modes": ["simulation"], "simulation_fidelity": "local_model_only", "vendor_validation": "not_performed",
                  "physical_transport": False, "environment_control_verified": False}
        prepared = PreparedHamiltonIncubation(intent, (artifact,), report, self.revision, "simulation")
        self.backend.validate(prepared)
        return prepared

    def describe(self, prepared):
        if prepared.configuration_revision != self.revision or prepared.mode != "simulation":
            raise MethodPreparationError("HAM_CYTOMAT_TUBE_PLAN_STALE", "Tube holder configuration changed")
        return {**prepared.report, "step_id": prepared.intent.step_id, "resource_requirements": {},
                "artifact_hashes": {artifact.name: artifact.sha256 for artifact in prepared.artifacts}}
