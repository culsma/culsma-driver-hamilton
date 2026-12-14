"""Identities supplied by the host that owns the open VENUS simulator."""
from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType
from typing import Mapping

from .plan import unsupported


@dataclass(frozen=True)
class PlateGrip:
    method: str
    height_above_bottom: float

    def __post_init__(self):
        if (self.method not in ('iswap_transport', 'core_transport')
                or type(self.height_above_bottom) not in (float, int)
                or not isfinite(self.height_above_bottom) or self.height_above_bottom < 0):
            unsupported('Invalid plate transport binding')


@dataclass(frozen=True)
class SdkStation:
    tip_pools: Mapping[str, str] = field(default_factory=dict)
    hhs_devices: Mapping[str, int] = field(default_factory=dict)
    grips: Mapping[str, PlateGrip] = field(default_factory=dict)

    def __post_init__(self):
        for name in ('tip_pools', 'hhs_devices', 'grips'):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        ids = tuple(self.hhs_devices.values())
        # The pinned HHSController.hsi queries an integer deviceId in 1..99.
        if any(type(x) is not int or not 1 <= x <= 99 for x in ids) or len(set(ids)) != len(ids):
            unsupported('HHS module bindings must identify distinct registered devices')
        if any(not isinstance(pool, str) or not pool.strip() for pool in self.tip_pools.values()):
            unsupported('Provide a named SDK tip pool for each selected rack')
        if len(set(self.tip_pools.values())) != len(self.tip_pools):
            unsupported('One SDK tip pool cannot identify multiple racks')
