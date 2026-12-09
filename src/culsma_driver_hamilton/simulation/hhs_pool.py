"""Validate configured HHS identity independently of emitted method parameters."""
from dataclasses import replace
import re

from .models import SimulationError, SimulationHHSProfile


class HHSPoolSimulation:
    def profile(self, raw):
        optional = {'labwares','connection_type','device_count','device_index','peripherybox_node'}
        if (not isinstance(raw,dict) or set(raw)-optional != {'profile_id','labware'}
                or raw['profile_id'] != 'vantage_b1_device5_fixture_r1'
                or not isinstance(raw['labware'],str)
                or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',raw['labware'])):
            raise SimulationError('HAM_LOCAL_HHS_PROFILE_INVALID')
        profile = SimulationHHSProfile(**raw)
        candidates = profile.labwares or (profile.labware,)
        if (not isinstance(candidates,(list,tuple)) or any(not isinstance(p,str) or not p for p in candidates)
                or len(set(candidates)) != len(candidates) or profile.labware not in candidates):
            raise SimulationError('HAM_LOCAL_HHS_PROFILE_INVALID')
        from culsma_driver_hamilton.instruments.heater_shaker.method import HamiltonHHSMethodInteractor
        HamiltonHHSMethodInteractor().validate_parameters('thermal_hold',37,2,profile.connection_type,
            profile.device_count,profile.device_index,profile.peripherybox_node)
        return replace(profile,labwares=tuple(candidates))

    def modules(self, raw):
        if (not isinstance(raw,dict) or not raw
                or any(not isinstance(k,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',k) for k in raw)):
            raise SimulationError('HAM_LOCAL_HHS_PROFILE_INVALID')
        return {name:self.profile(value) for name,value in raw.items()}

    def select(self, profile, module_id, plate):
        module = profile.hhs_modules.get(module_id)
        if module is None or plate not in module.labwares:
            raise SimulationError('HAM_LOCAL_HHS_MODULE_UNSUPPORTED',str(module_id))
        return replace(profile,hhs=replace(module,labware=plate))
