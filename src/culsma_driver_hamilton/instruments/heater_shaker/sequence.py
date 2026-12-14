"""One ordered action plan for a single heater shaker or a validated parallel group."""
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, auto


class HeaterShakerPhase(Enum):
    LOAD = auto()
    STOP_SHAKER_BEFORE = auto()
    STOP_HEAT_BEFORE = auto()
    LOCK = auto()
    START_HEAT = auto()
    WAIT_TEMPERATURE = auto()
    START_SHAKER = auto()
    START_HOLD = auto()
    WAIT_HOLD = auto()
    STOP_SHAKER = auto()
    STOP_HEAT = auto()
    UNLOCK = auto()
    UNLOAD = auto()


@dataclass(frozen=True)
class HeaterShakerLoad:
    temperature: float | None
    speed: int | None
    step_id: str = ''
    module_id: str = ''
    plate: str = ''
    endpoint: str | None = None

    @classmethod
    def from_intent(cls, intent, settings, convert_shaking=None):
        step = intent.step_id
        normalized = settings.get('step_intents', {}).get(step)
        if normalized is not None:
            intent = normalized
        elif intent.capability == 'orbital_shake' and convert_shaking is not None:
            intent = convert_shaking(intent)
        module = settings.get('step_settings', {}).get(step, settings)
        endpoint = module['transport_endpoint'] if module['loading'] == 'robot_transport_simulation' else None
        speed = intent.rate_rpm if intent.capability == 'orbital_shake' else None
        return cls(intent.temperature_celsius, speed, step, module['module_id'],
                   settings['step_labware'][step], endpoint)


@dataclass(frozen=True)
class HeaterShakerAction:
    phase: HeaterShakerPhase
    load: HeaterShakerLoad
    seconds: str | float | None = None

    @property
    def route(self) -> tuple[str, str] | None:
        if self.load.endpoint is not None:
            if self.phase == HeaterShakerPhase.LOAD:
                return self.load.plate, self.load.endpoint
            if self.phase == HeaterShakerPhase.UNLOAD:
                return self.load.endpoint, self.load.plate
        return None


class HeaterShakerSequence:
    @staticmethod
    def plan(loads: Sequence[HeaterShakerLoad],
             intervals: Sequence[str | float]) -> tuple[HeaterShakerAction, ...]:
        """Start all timers before waiting. Finish all treatments before unloading."""
        if not loads or not intervals:
            raise ValueError("A heater shaker group requires loads and hold intervals")
        actions = []
        for load in loads:
            for name in (HeaterShakerPhase.LOAD, HeaterShakerPhase.STOP_SHAKER_BEFORE,
                         HeaterShakerPhase.STOP_HEAT_BEFORE, HeaterShakerPhase.LOCK):
                actions.append(HeaterShakerAction(name, load))
        for name in (HeaterShakerPhase.START_HEAT, HeaterShakerPhase.WAIT_TEMPERATURE):
            for load in loads:
                if load.temperature is not None:
                    actions.append(HeaterShakerAction(name, load))
        for i, seconds in enumerate(intervals):
            for load in loads:
                if i == 0 and load.speed is not None:
                    actions.append(HeaterShakerAction(HeaterShakerPhase.START_SHAKER, load))
                actions.append(HeaterShakerAction(HeaterShakerPhase.START_HOLD, load, seconds))
            for load in loads:
                actions.append(HeaterShakerAction(HeaterShakerPhase.WAIT_HOLD, load, seconds))
                if i == len(intervals) - 1:
                    if load.speed is not None:
                        actions.append(HeaterShakerAction(HeaterShakerPhase.STOP_SHAKER, load))
                    if load.temperature is not None:
                        actions.append(HeaterShakerAction(HeaterShakerPhase.STOP_HEAT, load))
        for load in loads:
            actions.append(HeaterShakerAction(HeaterShakerPhase.UNLOCK, load))
            actions.append(HeaterShakerAction(HeaterShakerPhase.UNLOAD, load))
        return tuple(actions)
