"""Calculate liquid-transfer travel from the planned occupancy of a mounted support."""
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from importlib.resources import files
import json
from math import isfinite

from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse


@dataclass(frozen=True)
class MountedTravel:
    base_z_mm: float
    physical_plate_z_mm: float
    planning_lift_mm: float
    plate_height_mm: float
    obstacle_clearance_mm: float

    def __post_init__(self):
        if any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in vars(self).values()):
            raise MethodPreparationError('HAM_TRAVERSE_INVALID', 'Expected finite, non-negative geometry in mm')
        if self.physical_plate_z_mm < self.base_z_mm or self.plate_height_mm <= 0:
            raise MethodPreparationError('HAM_TRAVERSE_INVALID', 'Invalid installed plate geometry')

    @classmethod
    def from_installation(cls, resolved, base_z_mm, plate_height_mm):
        root = files('culsma_driver_hamilton')
        support = json.loads(root.joinpath('profiles', 'mounted', 'station-default.json').read_bytes())
        if resolved.support_model != support['support_model']:
            return None
        movement = json.loads(root.joinpath('instruments', 'pipetting', 'travel.json').read_bytes())
        return cls(base_z_mm, resolved.origin_mm[2], support['planning_lift_mm'],
                   plate_height_mm, movement['obstacle_clearance_mm'])

    def required_height(self, occupied):
        """Conservative envelope for all loaded-tip legs while the plate is on the support."""
        base, installed, lift, plate, clearance = (Decimal(str(value)) for value in (
            self.base_z_mm, self.physical_plate_z_mm, self.planning_lift_mm,
            self.plate_height_mm, self.obstacle_clearance_mm))
        top = max(installed, base + lift) + (plate if occupied else 0)
        height = (top + clearance).quantize(Decimal('0.1'), rounding=ROUND_CEILING)
        if height <= 245:
            return None  # Normal VENUS travel already clears this obstacle.
        return PipetteTraverse(float(height), float(height))

    def step_heights(self, step_ids, occupied_steps, explicit):
        """Combine the support envelope with stricter per-step travel requirements."""
        selections = dict(explicit)
        for step_id in step_ids:
            minimum = self.required_height(step_id in occupied_steps)
            if minimum is not None:
                current = selections.get(step_id, minimum)
                selections[step_id] = PipetteTraverse(max(current.begin_min_tip_z_mm, minimum.begin_min_tip_z_mm),
                                                     max(current.end_min_tip_z_mm, minimum.end_min_tip_z_mm))
        return selections
