"""Absolute VANTAGE tip traversal requirements and firmware request evidence."""
from dataclasses import dataclass
from decimal import Decimal
import re

from .models import MethodPreparationError


@dataclass(frozen=True)
class PipetteTraverse:
    begin_min_tip_z_mm: float
    end_min_tip_z_mm: float

    def validate_vantage_channel(self, channel):
        PipetteTraverse.from_json(vars(self))
        if channel != 1:
            raise MethodPreparationError('HAM_TRAVERSE_CHANNEL_UNSUPPORTED', 'Expected VANTAGE A1 PM channel 1')
        # Preserve the normal SDK travel floor and the moveAxis coordinate domain.
        if not all(245 <= height <= 350 for height in vars(self).values()):
            raise MethodPreparationError('HAM_TRAVERSE_INVALID', 'Mounted transit requires 245 to 350 mm')

    def approach(self, action, stroke_index):
        """Pre-position at transit Z before the native step can travel horizontally."""
        approach = {
            'aspirate': ('source', self.begin_min_tip_z_mm),
            'dispense': ('target', max(self.begin_min_tip_z_mm, self.end_min_tip_z_mm)),
            'tip_eject': ('waste', self.end_min_tip_z_mm),
        }
        if action == 'tip_pickup':
            return []
        symbol, height = approach[action]
        return [f'CulsmaPipetting::MountedTraverse(ML_STAR, {symbol}{stroke_index}, {height});']

    @classmethod
    def from_json(cls, row):
        fields = ('begin_min_tip_z_mm', 'end_min_tip_z_mm')
        if not isinstance(row, dict) or set(row) != set(fields):
            raise MethodPreparationError('HAM_TRAVERSE_INVALID', 'Expected both absolute tip heights in mm')
        for key in fields:
            value = row[key]
            # Four wire digits in tenths of a millimetre. This is a format bound,
            # not a statement about the travel available to an installed tool.
            if type(value) not in (int, float) or not 0 <= value <= 999.9 or Decimal(str(value)) * 10 % 1:
                raise MethodPreparationError('HAM_TRAVERSE_INVALID', f'{key} must be representable in 0.1 mm')
        return cls(*(row[key] for key in fields))


def request_traverse(lines, command, request_id):
    """Read one outgoing request in a selected run interval, ignoring its reply."""
    if command not in ('DA', 'DD') or type(request_id) is not int or not 0 <= request_id <= 9999:
        raise ValueError('Expected DA or DD and a four-digit request ID')
    action_field = 'at' if command == 'DA' else 'dm'
    prefix = re.compile(rf'A1PM{command}id0*{request_id}{action_field}[0-9]')
    matches = [line[match.start():].strip() for line in lines if (match := prefix.search(line))]
    if len(matches) != 1:
        raise ValueError(f'Expected one outgoing {command} request {request_id}, found {len(matches)}')
    heights = []
    for field in ('th', 'te'):
        tokens = [token for token in matches[0].split('&') if token.startswith(field)]
        if len(tokens) != 1 or not re.fullmatch(field + r'[0-9]{4}', tokens[0]):
            raise ValueError(f'Missing, malformed or repeated {field} in {command} request {request_id}')
        heights.append(int(tokens[0][2:]) / 10)
    return PipetteTraverse(*heights)


def wire_field_values(fields, name):
    """Read one field, including all channel values, from a VANTAGE request."""
    matches = re.findall(rf'{name}([0-9]+(?: [0-9]+)*)(?=&|[a-z]|$)', fields.strip())
    if len(matches) != 1:
        raise ValueError(f'Missing, malformed or repeated {name} in firmware request')
    return [int(value) for value in matches[0].split()]


def mounted_route_evidence(lines, profile, aspirate_id, dispense_id, eject_id):
    """Match each native operation and the acknowledged, raised XY move immediately before it."""
    requests = re.compile(r'A1PM(DN|DA|DD|TR|TP)id(\d+)(?=[a-z])([^\r\n]*)')
    wire = [m.groups() for line in lines if (m := requests.search(line))]
    result = {}
    previous = -1
    for command, identity, expected in (
        ('DA', aspirate_id, profile.begin_min_tip_z_mm),
        ('DD', dispense_id, max(profile.begin_min_tip_z_mm, profile.end_min_tip_z_mm)),
        ('TR', eject_id, profile.end_min_tip_z_mm),
    ):
        indices = [i for i, (cmd, ident, fields) in enumerate(wire)
                   if cmd == command and int(ident) == identity and not fields.startswith('er')]
        if len(indices) != 1 or indices[0] < previous + 3:
            raise ValueError(f'Missing or ambiguous {command} movement {identity}')
        index = indices[0]
        move, ack = wire[index - 2:index]
        if (move[0] != 'DN' or ack[0] != 'DN' or int(move[1]) != int(ack[1])
                or not re.fullmatch(r'er0+\s*', ack[2])):
            raise ValueError(f'Missing acknowledged DN move before {command} {identity}')
        channels = wire_field_values(move[2], 'tm')
        if channels[0] != 1 or any(channels[1:]):
            raise ValueError('Expected a DN move for channel 1 only')
        observed = {key: wire_field_values(move[2], key)[0] for key in ('th', 'zp', 'xp', 'yp')}
        if min(observed['th'], observed['zp']) < round(expected * 10):
            raise ValueError(f'DN did not request the configured height before {command} {identity}')
        for key in ('xp', 'yp'):
            if wire_field_values(wire[index][2], key)[0] != observed[key]:
                raise ValueError(f'DN destination differs from {command} {identity} in {key}')
        result[command] = {'move_id': int(move[1]), 'command_id': identity,
                           'traverse_mm': observed['th'] / 10, 'target_z_mm': observed['zp'] / 10}
        previous = index
    return result
