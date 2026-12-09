"""Local simulator data only; no compiler, transport or persistence dependencies."""
from dataclasses import dataclass, field
from ..models import MethodArtifact

# Fixed simulation data in the checked C5 library; not sensor observations.
CYTOMAT_FIXED_READBACK = (
    ('source', 'fixed_simulation_stub'), ('temperature_nominal', '21.0'), ('temperature_actual', '22.2'),
    ('humidity_nominal', '23.1'), ('humidity_actual', '24.5'), ('co2_nominal', '25.6'),
    ('co2_actual', '26.8'), ('o2_nominal', '27.7'), ('o2_actual', '28.9'))


class SimulationError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        super().__init__(code + (": " + detail if detail else ""))


@dataclass(frozen=True)
class SimulationHiGProfile:
    profile_id: str
    labware: str
    labwares: tuple[str, ...] = ()


@dataclass(frozen=True)
class SimulationHHSProfile:
    profile_id: str
    labware: str
    labwares: tuple[str, ...] = ()
    connection_type: str = "Vantage"
    device_count: int = 5
    device_index: int = 5
    peripherybox_node: str = "B1"


@dataclass(frozen=True)
class SimulationCytomatProfile:
    profile_id: str
    labware: str
    labwares: tuple[str, ...] = ()
    port: int = 1
    stacker: int = 1
    level: int = 1


@dataclass(frozen=True)
class SimulationMagneticProfile:
    profile_id: str
    labware: str
    module_id: str
    labwares: tuple[str, ...] = ()


@dataclass(frozen=True)
class SimulationCompatibilityProfile:
    profile_id: str
    channel_index: int
    min_volume_uL: str
    max_volume_uL: str
    volume_resolution_uL: str
    tip_capacity_uL: str
    liquid_classes: tuple[str, ...]
    aspiration_heights_mm: tuple[str, ...]
    dispense_heights_mm: tuple[str, ...]
    hig: SimulationHiGProfile | None = None
    hhs: SimulationHHSProfile | None = None
    hhs_modules: dict[str, SimulationHHSProfile] = field(default_factory=dict)
    cytomat: SimulationCytomatProfile | None = None
    magnetic: SimulationMagneticProfile | None = None
    cytomat_tubes: dict[str, tuple[frozenset[str], ...]] | None = None
    hhs_vortex: frozenset[str] | None = None
    aspiration_methods: tuple = ()
    available_channels: tuple[int, ...] = ()
    channel_coordinates: tuple = ()
    head96_liquid_classes: dict[str, str] = field(default_factory=dict)
    tip_methods: dict = field(default_factory=dict)


@dataclass(frozen=True)
class DecodedAction:
    kind: str
    function: str
    line: int
    location: str = ""
    volume_uL: str = "0"
    parameters: tuple[tuple[str, str], ...] = ()
    labware: str = ""
    module_id: str = ""
    channel_index: int = 0
    channel_actions: tuple = ()


@dataclass(frozen=True)
class DecodedMethod:
    entrypoint: str
    bundle_sha256: str
    files: tuple[tuple[str, str], ...]
    actions: tuple[DecodedAction, ...]
    layout_positions: frozenset[str]
    completion_unit: str = 'operation'


@dataclass
class SimulationState:
    vessels: dict[str, dict[str, str]]
    aliases: dict[str, str]
    available_tips: list[str]
    waste_positions: list[str]
    used_tips: list[str] = field(default_factory=list)
    returned_tip_origins: dict[str, str] = field(default_factory=dict)
    tip_identity: str | None = None
    tip_attached: bool = False
    channel_volume_uL: str = "0"
    revision: int = 0
    blocked: bool = False
    channels: dict = field(default_factory=dict)
    plate_locations: dict[str, str] = field(default_factory=dict)
    gripper_plate: str | None = None
    gripper_parked: bool = False
    deck_offsets_mm: dict[str, str] = field(default_factory=dict)
    hig_connected: bool = False
    hig_homed: bool = False
    hig_shield_open: bool = False
    hig_spinning: bool = False
    active_spin_parameters: dict[str, str] = field(default_factory=dict)
    spin_count: int = 0
    virtual_time_seconds: str = "0"
    hhs_connected: bool = False
    hhs_module_id: str = ""
    hhs_device_states: dict = field(default_factory=dict)
    hhs_locked: bool = False
    hhs_shaking_rpm: int = 0
    hhs_temperature_setpoint: str | None = None
    hhs_temperature_acknowledged: bool = False
    hhs_timer_seconds: str | None = None
    hhs_cycle_count: int = 0
    cytomat_connected: bool = False
    cytomat_environment: dict[str, str] = field(default_factory=dict)
    cytomat_readback: dict[str, str] = field(default_factory=dict)
    cytomat_slots: dict[str, str] = field(default_factory=dict)
    cytomat_timer_seconds: str | None = None
    cytomat_hold_completed: bool = False
    cytomat_cycle_count: int = 0
    magnetic_producer: str | None = None
    magnetic_waited: bool = False


@dataclass(frozen=True)
class SimulationResult:
    outcome: str
    evidence: dict
    consumed_tips: int = 0


@dataclass(frozen=True)
class SimulationBundleRequest:
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    mode: str = 'simulation'
