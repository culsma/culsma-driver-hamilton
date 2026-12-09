"""Validate a hash-bound declaration of positions, not the private LAY format."""
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonHslProfile, HamiltonLayoutContract, HamiltonLayoutObject
from ..models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonDeviceContext


def validate_layout_bindings(context: HamiltonDeviceContext, profile: HamiltonHslProfile) -> None:
    contract = profile.layout_contract
    if contract is None:
        return  # Legacy API: manifest explicitly records that no declaration was provided.
    if not isinstance(contract, HamiltonLayoutContract) or contract.layout_sha256 != profile.layout.sha256:
        raise MethodPreparationError("HAM_LAYOUT_CONTRACT_MISMATCH", "Layout declaration must match the exact LAY hash")
    if not isinstance(contract.objects, tuple) or not contract.objects:
        raise MethodPreparationError("HAM_LAYOUT_CONTRACT_INVALID", "Explicit labware declarations required")
    objects = {}
    for obj in contract.objects:
        if (not isinstance(obj, HamiltonLayoutObject) or not isinstance(obj.labware_id, str)
                or not obj.labware_id.strip() or obj.labware_id in objects
                or not isinstance(obj.positions, tuple) or not obj.positions
                or any(not isinstance(p, str) or not p.strip() for p in obj.positions)
                or len(set(obj.positions)) != len(obj.positions)
                or (obj.definition_path is not None and (not isinstance(obj.definition_path, str) or not obj.definition_path.strip()))):
            raise MethodPreparationError("HAM_LAYOUT_CONTRACT_INVALID", "Unique labware IDs and position IDs required")
        objects[obj.labware_id] = obj
    positions = [b.position for b in context.bindings] + list(profile.tip_positions) + [profile.waste_position]
    for position in positions:
        if position.labware_id not in objects:
            raise MethodPreparationError("HAM_LAYOUT_OBJECT_UNDECLARED", position.labware_id)
        if position.position not in objects[position.labware_id].positions:
            raise MethodPreparationError("HAM_LAYOUT_POSITION_UNDECLARED", position.labware_id + ":" + position.position)
