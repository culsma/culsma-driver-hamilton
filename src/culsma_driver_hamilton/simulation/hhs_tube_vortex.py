"""Decode local HHS tube requests into the existing HHS command-state model."""
from hashlib import sha256
import json
from math import isfinite
import re

from ..processing_models import HHS_VORTEX_MAXIMUM_SECONDS, HHS_VORTEX_RATE_RANGE_RPM, HHS_VORTEX_SCHEMA
from .models import DecodedAction, DecodedMethod, SimulationError


def load_hhs_vortex_positions(profile):
    if not isinstance(profile, dict) or set(profile) not in ({'labware', 'positions'}, {'labwares', 'positions'}):
        raise SimulationError('HAM_LOCAL_HHS_VORTEX_PROFILE_INVALID')
    names = profile.get('labwares', [profile.get('labware')])
    if (not isinstance(names, list) or not names
            or any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) for name in names)
            or len(set(names)) != len(names)
            or not isinstance(profile['positions'], list) or not profile['positions']
            or any(not isinstance(well, str) or not well.isdecimal() for well in profile['positions'])
            or len(set(profile['positions'])) != len(profile['positions'])):
        raise SimulationError('HAM_LOCAL_HHS_VORTEX_PROFILE_INVALID')
    return frozenset(f'{name}/{well}' for name in names for well in profile['positions'])


def decode_hhs_vortex(files, entrypoint, positions):
    if set(files) != {entrypoint}:
        raise SimulationError('HAM_LOCAL_HHS_VORTEX_FILES_INVALID')
    raw = files[entrypoint]
    request = json.loads(raw)
    if (not isinstance(request, dict) or set(request) != {'schema', 'labware', 'well', 'rate_rpm', 'seconds'}
            or request['schema'] != HHS_VORTEX_SCHEMA
            or not isinstance(request['labware'], str) or not isinstance(request['well'], str)
            or type(request['rate_rpm']) is not int
            or not HHS_VORTEX_RATE_RANGE_RPM[0] <= request['rate_rpm'] <= HHS_VORTEX_RATE_RANGE_RPM[1]
            or type(request['seconds']) not in (int, float) or not isfinite(request['seconds'])
            or not 0 < request['seconds'] <= HHS_VORTEX_MAXIMUM_SECONDS):
        raise SimulationError('HAM_LOCAL_HHS_VORTEX_REQUEST_INVALID')
    location = f"{request['labware']}/{request['well']}"
    if location not in (positions or ()):
        raise SimulationError('HAM_LOCAL_HHS_VORTEX_POSITION_UNCONFIGURED')
    commands = (
        ('connect', 'InitializeDevices', (('fixture', 'tube'),)),
        ('fixture_enter', 'DeclaredFixtureLoad', ()),
        ('lock', 'SetPlateLock', (('locked', '1'),)),
        ('start_shaker', 'StartShaker', (('rpm', str(request['rate_rpm'])),)),
        ('timer_start', 'SetTimer', (('seconds', str(request['seconds'])),)),
        ('timer_wait', 'WaitTimer', ()),
        ('stop_shaker', 'StopShaker', ()),
        ('lock', 'SetPlateLock', (('locked', '0'),)),
        ('fixture_leave', 'DeclaredFixtureUnload', ()),
        ('disconnect', 'Terminate', ()),
    )
    actions = tuple(DecodedAction(f'hhs_{kind}', function, 0, location, parameters=parameters)
                    for kind, function, parameters in commands)
    digest = sha256(raw).hexdigest()
    return DecodedMethod(entrypoint, digest, ((entrypoint, digest),), actions, frozenset({location}))
