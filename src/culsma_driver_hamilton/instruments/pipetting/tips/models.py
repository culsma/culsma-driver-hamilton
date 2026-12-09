"""Immutable tip method capabilities and installed stock identities."""
from dataclasses import dataclass
from enum import StrEnum
from culsma_driver_hamilton.hardware_profile_models import HamiltonHardwareProfileRef


class VolumeRangeOrigin(StrEnum):
    MANUFACTURER_CHANNEL = 'manufacturer_channel'
    MANUFACTURER_TIP = 'manufacturer_tip'
    METHOD = 'method'
    STATION = 'station_configuration'
    LEGACY = 'legacy_configuration'
    CAPACITY = 'tip_capacity'


@dataclass(frozen=True)
class VolumeRangeEvidence:
    origin: VolumeRangeOrigin
    minimum_uL: float
    maximum_uL: float
    title: str
    location: str
    locator: str
    profile: HamiltonHardwareProfileRef | None = None
    liquid_classes: tuple[str, ...] = ()


@dataclass(frozen=True)
class TipMethod:
    model: str
    capacity_uL: float
    minimum_uL: float
    maximum_uL: float
    liquid_class: str
    range_evidence: tuple[VolumeRangeEvidence, ...] = ()

    def supports(self, volume):
        """The minimum is advisory; positive volume and maximum remain mandatory."""
        return 0 < volume <= self.maximum_uL


@dataclass(frozen=True)
class TipCapability:
    index: int
    resource_id: str
    model: str
    capacity_uL: float
    minimum_uL: float
    maximum_uL: float
    liquid_class: str
    range_evidence: tuple[VolumeRangeEvidence, ...] = ()

    def supports(self, volume):
        """The minimum is advisory; positive volume and maximum remain mandatory."""
        return 0 < volume <= self.maximum_uL


