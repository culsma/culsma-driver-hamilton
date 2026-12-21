"""Immutable tip method capabilities and installed stock identities."""
from dataclasses import dataclass
from enum import StrEnum
from culsma_driver_hamilton.hardware_profile_models import HamiltonHardwareProfileRef


class TipAction(StrEnum):
    PICKUP = 'tip_pickup'
    EJECT = 'tip_eject'


class TipDisposal(StrEnum):
    DISCARD = 'discard'
    RETURN_TO_ORIGIN = 'return_to_origin'

    @classmethod
    def parse(cls, value):
        from culsma_driver_hamilton.models import MethodPreparationError
        if isinstance(value, cls):
            return value
        if type(value) is str:
            try:
                return cls(value)
            except ValueError:
                pass
        raise MethodPreparationError('HAM_TIP_POLICY_UNSUPPORTED', 'Unknown tip disposal')


@dataclass(frozen=True)
class TipSelection:
    """The common identity fields in both legacy and model-specific reports."""
    step_id: str
    action_id: str
    rack: str
    position: str
    pickup: bool
    eject: bool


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


