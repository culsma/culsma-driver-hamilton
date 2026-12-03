"""Decode the emitted raised movement and check every channel's route."""
from decimal import Decimal
from .models import DecodedAction, SimulationError
from .channels import validate_channel_geometry


def decode_mounted_motion(function, values, sequences, positions, profile, line):
    move = function == 'MountedTraverse'
    expected = ('reference', 'reference', 'string', 'number') if move else ('reference', 'string', 'number')
    if tuple(kind for kind, _ in values) != expected or values[0][1] != 'ML_STAR':
        raise SimulationError('HAM_LOCAL_MOUNTED_ARGUMENTS_INVALID')
    mask, height = values[-2][1], values[-1][1]
    if len(mask) != 8 or set(mask) - {'0', '1'} or '1' not in mask:
        raise SimulationError('HAM_LOCAL_CHANNEL_PATTERN_INVALID')
    channels = [i + 1 for i, c in enumerate(mask) if c == '1']
    if not set(channels) <= set(profile.available_channels or (profile.channel_index,)):
        raise SimulationError('HAM_LOCAL_CHANNEL_UNAVAILABLE')
    if not Decimal(245) <= height <= Decimal(350) or height % Decimal('0.1'):
        raise SimulationError('HAM_LOCAL_MOUNTED_HEIGHT_INVALID')
    locations = [''] * len(channels)
    if move:
        locations, ready = sequences.get(values[1][1], ([], False))
        locations = locations if isinstance(locations, (list, tuple)) else [locations]
        if not ready or len(locations) != len(channels) or not set(locations) <= positions:
            raise SimulationError('HAM_LOCAL_CHANNEL_SEQUENCE_INVALID')
        validate_channel_geometry(channels, locations, profile.channel_coordinates)
    return [DecodedAction('mounted_move' if move else 'mounted_retract', function, line,
                          location, parameters=(('height_mm', str(height)),), channel_index=channel)
            for channel, location in zip(channels, locations)]


def validate_mounted_routes(actions):
    """Raised positioning must match the next liquid/eject call on that channel.

    Also reject moving another lane horizontally before a lowered, held tip has
    been retracted. This checks emitted order, not the compiler's grouping plan.
    """
    if not any(a.kind.startswith('mounted_') for a in actions):
        return
    from itertools import groupby
    pending, lowered, required = {}, set(), set()
    held_heights = {}
    for _, rows in groupby(actions, key=lambda a: a.line):
        phase = list(rows)
        channels = {a.channel_index for a in phase}
        kind = phase[0].kind
        if kind == 'mounted_retract':
            held_heights.update((a.channel_index, Decimal(dict(a.parameters)['height_mm'])) for a in phase)
            lowered -= channels
            required |= channels
        elif kind == 'mounted_move':
            if lowered - channels:
                raise SimulationError('HAM_LOCAL_MOUNTED_RETRACTION_MISSING')
            height = max(Decimal(dict(a.parameters)['height_mm']) for a in phase)
            if any(z < height for channel, z in held_heights.items() if channel not in channels):
                raise SimulationError('HAM_LOCAL_MOUNTED_CLEARANCE_INSUFFICIENT')
            held_heights.update((a.channel_index, Decimal(dict(a.parameters)['height_mm'])) for a in phase)
            if set(pending) & channels:
                raise SimulationError('HAM_LOCAL_MOUNTED_ROUTE_MISMATCH')
            pending.update((a.channel_index, a.location) for a in phase)
            lowered -= channels
            required |= channels
        elif kind in ('aspirate', 'dispense', 'tip_eject'):
            for action in phase:
                if action.channel_index in required and pending.pop(action.channel_index, None) != action.location:
                    raise SimulationError('HAM_LOCAL_MOUNTED_ROUTE_MISMATCH')
            if kind == 'tip_eject':
                lowered -= channels
                required -= channels
                for channel in channels:
                    held_heights.pop(channel, None)
            else:
                lowered |= channels
                held_heights.update(dict.fromkeys(channels, Decimal(245)))
        elif kind == 'tip_pickup':
            if lowered & required:
                raise SimulationError('HAM_LOCAL_MOUNTED_RETRACTION_MISSING')
            lowered |= channels
            held_heights.update(dict.fromkeys(channels, Decimal(245)))
    if pending:
        raise SimulationError('HAM_LOCAL_MOUNTED_ROUTE_INCOMPLETE')


def apply_mounted_motion(action, state):
    current = state.channels.setdefault(str(action.channel_index), {'tip_attached': False, 'volume_uL': '0'})
    if not current['tip_attached']:
        raise SimulationError('HAM_LOCAL_TIP_MISSING')
    current['tip_z_mm'] = dict(action.parameters)['height_mm']
    if action.kind == 'mounted_move':
        current['location'] = action.location
    state.revision += 1
    return {'kind': action.kind, 'function': action.function, 'line': action.line,
            'status': 'returned', 'revision': state.revision, 'channel': action.channel_index,
            'height_mm': current['tip_z_mm'], 'location': current.get('location'),
            'scope': 'local_model', 'physical_clearance_verified': False}
