"""Independent decoding checks for native mixing, without compiler plan input."""
from decimal import Decimal
from .models import SimulationError


class HamiltonMixSimulation:
    def requested(self, parameters):
        return Decimal(str(parameters.get('mixCycles', 0))) != 0

    def validate(self, parameters, main_volume, profile):
        cycles = Decimal(str(parameters['mixCycles']))
        volume = Decimal(str(parameters['mixVolume']))
        if (cycles != cycles.to_integral_value() or not 1 <= cycles <= 99
                or not volume.is_finite() or not 0 < volume <= Decimal(profile.max_volume_uL)
                or volume % Decimal(profile.volume_resolution_uL) or main_volume != 0):
            raise SimulationError('HAM_LOCAL_MIX_INVALID', 'Expected full cycles with zero final draw')
        if any(Decimal(str(parameters[k])) != 0 for k in
               ('aspirateMode', 'capacitiveLLD', 'pressureLLD', 'liquidFollowing', 'submergeDepth', 'mixPosition')):
            raise SimulationError('HAM_LOCAL_MIX_INVALID', 'Mixing requires selected fixed height without extra descent')
        return int(cycles), volume

    def verify_aspiration(self, action, state, profile, inventory, volume):
        from .aspiration import AspirationSimulationRules
        from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry
        from culsma_driver_hamilton.instruments.pipetting.mixing import MixingHeightSelection
        rule = AspirationSimulationRules().resolve(action, state, profile)
        if rule is None:
            return
        args = dict(action.parameters)
        geometry = Geometry.from_records(rule['container'], rule['tip'])
        selection = MixingHeightSelection()
        selected = selection.select(geometry, rule['limits'], inventory, volume, rule['evidence'])
        if selected is None:
            raise SimulationError('HAM_LOCAL_ASPIRATION_METHOD_MISMATCH', action.location)
        if 'livePolicy' in args:
            live = selection.select(geometry, rule['limits'], None, volume, rule['evidence'])
            if live is None or args['livePolicy'] != live.encode():
                raise SimulationError('HAM_LOCAL_ASPIRATION_METHOD_MISMATCH', action.location)
        elif any(Decimal(args[k]) != Decimal(str(v)) for k, (v, _, _) in selected.arguments().items()):
            raise SimulationError('HAM_LOCAL_ASPIRATION_METHOD_MISMATCH', action.location)
