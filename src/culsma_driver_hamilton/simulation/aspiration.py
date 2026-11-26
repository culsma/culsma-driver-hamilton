"""Compare the decoded native command against the loaded vessel and attached tip."""
from decimal import Decimal

from ..aspiration.geometry import Geometry
from ..aspiration.selection import select_method
from .models import SimulationError


def verify_aspiration(action, state, profile, inventory, volume):
    args = dict(action.parameters)
    labware, position = action.location.rsplit('/', 1)
    candidates = [r for r in profile.aspiration_methods
                  if r['labware'] == labware and r['liquid_class'] == args.get('liquidClass')]
    if not candidates:
        return  # Decoder applied the legacy method checks.
    mounted = state.plate_locations.get(labware, 'deck:'+labware) != 'deck:'+labware
    rack = state.used_tips[-1].rsplit('/', 1)[0]
    rules = [r for r in candidates if r['rack'] == rack and r['mounted'] == mounted]
    if not rules:
        # Other explicitly bound station methods retain the legacy fixed-height checks.
        if (Decimal(args['liquidHeight']) not in tuple(map(Decimal, profile.aspiration_heights_mm))
                or any(Decimal(args[k]) for k in ('aspirateMode', 'capacitiveLLD', 'pressureLLD', 'liquidFollowing',
                                                   'submergeDepth', 'touchOff', 'aspPosAboveTouch'))):
            raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', action.location)
        return
    rules = [r for r in rules if position in r['container']['positions']]
    if len(rules) != 1:
        raise SimulationError('HAM_LOCAL_ASPIRATION_PROFILE_INVALID', action.location)
    rule = rules[0]
    method = select_method(Geometry.from_records(rule['container'], rule['tip']), rule['limits'],
                           inventory, volume, rule['evidence'])
    if method is None or any(Decimal(args[k]) != Decimal(str(v))
                             for k, (v, _, _) in method.arguments().items()):
        raise SimulationError('HAM_LOCAL_ASPIRATION_METHOD_MISMATCH', action.location)
