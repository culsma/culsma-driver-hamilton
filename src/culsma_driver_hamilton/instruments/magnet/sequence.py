"""Resolve validated magnet commands to ordered plate travel and wait actions."""
from dataclasses import dataclass


@dataclass(frozen=True)
class MagnetMove:
    plate: str
    source: str
    destination: str


@dataclass(frozen=True)
class MagnetWait:
    plate: str
    module_id: str
    seconds: float


class MagnetSequence:
    @staticmethod
    def plan(commands, endpoint):
        actions = []
        for command in commands:
            plate = command['labware']
            match command['kind']:
                case 'magnetic_dock':
                    actions.append(MagnetMove(plate, plate, endpoint))
                case 'magnetic_remove':
                    actions.append(MagnetMove(plate, endpoint, plate))
                case 'magnetic_wait':
                    actions.append(MagnetWait(plate, command['module_id'], command['seconds']))
                case _:
                    raise ValueError(f"Unknown magnet command {command['kind']}")
        return tuple(actions)
