"""Compare the decoded native command against the loaded vessel and attached tip."""
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import AspirationMethodSelector
from decimal import Decimal

from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry
from .models import SimulationError


class AspirationSimulationRules:
    """Resolve vessel/tip station rules for any aspiration-based action."""

    def resolve(self, action, state, profile):
        args = dict(action.parameters)
        labware, position = action.location.rsplit('/', 1)
        candidates = [r for r in profile.aspiration_methods
                      if r['labware'] == labware and r['liquid_class'] == args.get('liquidClass')]
        if not candidates:
            return  # Decoder applied the legacy method checks.
        mounted = state.plate_locations.get(labware, 'deck:'+labware) != 'deck:'+labware
        rack = (state.tip_identity or state.used_tips[-1]).rsplit('/', 1)[0]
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
        return rules[0]


def verify_aspiration(action, state, profile, inventory, volume):
    rule = AspirationSimulationRules().resolve(action, state, profile)
    if rule is None:
        return
    args = dict(action.parameters)
    geometry = Geometry.from_records(rule['container'], rule['tip'])
    if 'livePolicy' in args:
        from culsma_driver_hamilton.instruments.pipetting.aspiration.detected import DetectedSourceDecision, compile_volume_bands
        policy = DetectedSourceDecision(geometry,
            compile_volume_bands(geometry, rule['limits'], volume, rule['evidence']), rule['evidence'])
        if args['livePolicy'] != policy.encode():
            raise SimulationError('HAM_LOCAL_ASPIRATION_METHOD_MISMATCH', action.location)
        selected = next((b.decision for b in policy.bands if b.contains(Decimal(str(inventory)))), None)
        expected = AspirationMethodSelector().select(geometry, rule['limits'], inventory, volume, rule['evidence'])
        if selected is None or selected != expected:
            raise SimulationError('HAM_LOCAL_ASPIRATION_METHOD_MISMATCH', action.location)
        return
    method = AspirationMethodSelector().select(geometry, rule['limits'], inventory, volume, rule['evidence'])
    if method is None or any(Decimal(args[k]) != Decimal(str(v))
                             for k, (v, _, _) in method.arguments().items()):
        raise SimulationError('HAM_LOCAL_ASPIRATION_METHOD_MISMATCH', action.location)
