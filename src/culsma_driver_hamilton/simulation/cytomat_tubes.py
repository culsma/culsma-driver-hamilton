"""Model a local Cytomat holder transfer and timed exposure."""
from decimal import Decimal
from hashlib import sha256
import json
from math import isfinite

from .models import DecodedAction, DecodedMethod, SimulationError


class HamiltonCytomatTubeSimulationInteractor:
    def load_profile(self, configuration):
        if (not isinstance(configuration, dict) or not configuration
                or any(not isinstance(labware, str) or not labware or not isinstance(groups, list) or not groups
                       for labware, groups in configuration.items())):
            raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_PROFILE_INVALID")
        result = {}
        for labware, groups in configuration.items():
            if any(not isinstance(group, list) or not group
                   or any(not isinstance(well, str) or not well.isdecimal() for well in group)
                   for group in groups):
                raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_PROFILE_INVALID")
            wells = [well for group in groups for well in group]
            if len(wells) != len(set(wells)):
                raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_PROFILE_INVALID")
            result[labware] = tuple(frozenset(group) for group in groups)
        return result

    def decode(self, files, entrypoint, profile):
        if set(files) != {entrypoint}:
            raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_FILES_INVALID")
        raw = files[entrypoint]
        request = json.loads(raw)
        legacy = isinstance(request, dict) and request.get("schema") == "hamilton_local_cytomat_tube_v1"
        fields = {"schema", "labware", "wells", "temperature_celsius", "seconds"}
        if not legacy:
            fields.add("environment")
        if (not isinstance(request, dict)
                or set(request) != fields
                or request["schema"] not in ("hamilton_local_cytomat_tube_v1", "hamilton_local_cytomat_tube_v2")
                or not isinstance(request["wells"], list)
                or any(not isinstance(well, str) for well in request["wells"])
                or len(set(request["wells"])) != len(request["wells"])
                or set(request["wells"]) not in (profile.cytomat_tubes or {}).get(request["labware"], ())
                or type(request["temperature_celsius"]) not in (int, float)
                or not isfinite(request["temperature_celsius"])
                or not (request["temperature_celsius"] == 22 if legacy else 22 <= request["temperature_celsius"] <= 50)
                or type(request["seconds"]) not in (int, float)
                or not isfinite(request["seconds"]) or not 0 < request["seconds"] <= (3600 if legacy else 72 * 3600)):
            raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_REQUEST_INVALID")
        environment = request.get("environment", {})
        if (not isinstance(environment, dict) or set(environment) - {"co2", "o2", "humidity"}
                or any(type(v) not in (int, float) or not isfinite(v) or not 0 <= v <= 100
                       for v in environment.values())):
            raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_REQUEST_INVALID")
        positions = frozenset(request["labware"] + "/" + well for well in request["wells"])
        parameters = (("temperature_celsius", format(request["temperature_celsius"], 'g')),
                      ("seconds", str(request["seconds"])),
                      *((name + "_percent", str(value)) for name, value in sorted(environment.items())))
        holder = ",".join(sorted(positions))
        actions = tuple(DecodedAction("cy_tube_" + phase, phase, 0, holder, parameters=parameters)
                        for phase in ("store", "hold", "retrieve"))
        digest = sha256(raw).hexdigest()
        return DecodedMethod(entrypoint, digest, ((entrypoint, digest),), actions, positions)

    def apply(self, action, state, profile):
        phase = action.function
        slot = "1:1"
        holder = action.location
        parameters = dict(action.parameters)
        if phase == "store":
            if (state.cytomat_connected or state.cytomat_slots or state.tip_attached
                    or not set(holder.split(",")) <= set(state.aliases)):
                raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_STORE_UNSAFE")
            state.cytomat_slots[slot] = holder
        elif state.cytomat_slots.get(slot) != holder:
            raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_HOLDER_ABSENT")
        elif phase == "hold":
            if state.cytomat_hold_completed:
                raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_DUPLICATE_HOLD")
            state.virtual_time_seconds = str(Decimal(state.virtual_time_seconds) + Decimal(parameters["seconds"]))
            state.cytomat_hold_completed = True
        elif phase == "retrieve" and state.cytomat_hold_completed:
            del state.cytomat_slots[slot]
            state.cytomat_hold_completed = False
            state.cytomat_cycle_count += 1
        else:
            raise SimulationError("HAM_LOCAL_CYTOMAT_TUBE_SEQUENCE_INVALID")
        state.revision += 1
        return {"kind": action.kind, "function": phase, "location": holder, "parameters": parameters,
                "status": "returned", "revision": state.revision, "fidelity": "local_model_only"}
