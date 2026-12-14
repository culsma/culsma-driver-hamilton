"""Absolute VANTAGE tip traversal requirements and firmware request evidence."""
from dataclasses import dataclass
from decimal import Decimal
import re

from culsma_driver_hamilton.models import MethodPreparationError


@dataclass(frozen=True)
class PipetteTraverse:
    begin_min_tip_z_mm: float
    end_min_tip_z_mm: float

    @classmethod
    def shared_arm(cls, phases):
        heights = [f.pipette_traverse for phase in phases for f, _ in phase.members if f.pipette_traverse]
        return cls(max(h.begin_min_tip_z_mm for h in heights),
                   max(h.end_min_tip_z_mm for h in heights)) if heights else None

    def validate_vantage_channel(self, channel):
        PipetteTraverse.from_json(vars(self))
        if type(channel) is not int or not 1 <= channel <= 8:
            raise MethodPreparationError('HAM_TRAVERSE_CHANNEL_UNSUPPORTED', 'Expected an installed pipetting channel index from 1 to 8')
        # Preserve the configured raised-route envelope (not a hardware travel limit).
        if not all(245 <= height <= 350 for height in vars(self).values()):
            raise MethodPreparationError('HAM_TRAVERSE_INVALID', 'Mounted transit requires 245 to 350 mm')

    def action_height(self, action):
        """Use a common obstacle envelope for every held-tip leg."""
        return dict.fromkeys(('tip_pickup', 'aspirate', 'dispense', 'tip_eject'),
                             max(vars(self).values()))[action]

    @staticmethod
    def needs_approach(action):
        return action != 'tip_pickup'

    @staticmethod
    def needs_retraction(action):
        return action != 'tip_eject'

    def approach(self, action, stroke_index, channel=1):
        symbol = {'aspirate': 'source', 'dispense': 'target', 'tip_eject': 'waste', 'tip_pickup': 'tip'}[action]
        mask = ''.join('1' if c == channel else '0' for c in range(1, 9))
        return self.approach_sequence(action, f'{symbol}{stroke_index}', mask)

    def approach_sequence(self, action, sequence, mask):
        if not self.needs_approach(action):
            return []
        return [f'CulsmaPipetting::MountedTraverse(ML_STAR, {sequence}, "{mask}", {self.action_height(action)});']

    def depart(self, action, mask):
        # Native liquid calls may end at their default height. Raise locally in Z
        # before another channel's next phase can move the shared arm in X/Y.
        if not self.needs_retraction(action):
            return []
        return [f'CulsmaPipetting::MountedRetract(ML_STAR, "{mask}", {max(vars(self).values())});']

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
        active = [i for i, value in enumerate(channels) if value == 1]
        native_channels = wire_field_values(wire[index][2], 'tm')
        if (not active or any(value not in (0, 1) for value in channels)
                or active != [i for i, value in enumerate(native_channels) if value == 1]):
            raise ValueError('DN channel mask differs from the native operation')
        observed = {key: wire_field_values(move[2], key) for key in ('th', 'zp', 'xp', 'yp')}
        channel_evidence = []
        for channel in active:
            values = {}
            for key, vector in observed.items():
                # Legacy scalar th is a shared height; position arrays are indexed.
                offset = 0 if key == 'th' and len(vector) == 1 else channel
                if offset >= len(vector):
                    raise ValueError(f'Missing {key} for channel {channel + 1}')
                values[key] = vector[offset]
            if min(values['th'], values['zp']) < round(expected * 10):
                raise ValueError(f'DN did not request the configured height for channel {channel + 1}')
            for key in ('xp', 'yp'):
                destination = wire_field_values(wire[index][2], key)
                if channel >= len(destination) or destination[channel] != values[key]:
                    raise ValueError(f'DN destination differs from {command} {identity} in {key}')
            channel_evidence.append({'channel': channel + 1, 'traverse_mm': values['th'] / 10,
                                     'target_z_mm': values['zp'] / 10})
        result[command] = {'move_id': int(move[1]), 'command_id': identity,
                           'traverse_mm': min(c['traverse_mm'] for c in channel_evidence),
                           'target_z_mm': min(c['target_z_mm'] for c in channel_evidence)}
        if active != [0]:
            result[command]['channels'] = channel_evidence
        previous = index
    return result
