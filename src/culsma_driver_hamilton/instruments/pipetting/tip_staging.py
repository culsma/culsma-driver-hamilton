"""Plan physical tip transfers to a declared empty support, without mutating stock."""
from dataclasses import replace
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonLiquidPosition
from culsma_driver_hamilton.instruments.pipetting.multichannel import ChannelPhase, HamiltonMultichannel


class HamiltonTipStaging:
    def move_tip_to_support(self, fragment, position, channel):
        """Keep the original tip identity; add distinct preparation action tokens."""
        pickup, eject = fragment.actions[0], fragment.actions[-1]
        stroke = replace(pickup.stroke, action_id=pickup.stroke.action_id + ':stage', volume_uL=0)
        actions = tuple(replace(a, stroke=stroke, channel_index=channel, arguments=tuple(
            replace(p, value=''.join('1' if c == channel else '0' for c in range(1, 9)))
            if p.name == 'channelVariable' else p for p in a.arguments)) for a in (pickup, eject))
        sequences = tuple(replace(s, position=position) if s.symbol.startswith('waste') else s
                          for s in fragment.sequences)
        return replace(fragment, actions=actions, sequences=sequences)

    def plan_tip_moves(self, fragments, positions, profile):
        """Batch only when both the pickup and return geometry permit it."""
        if len(fragments) != len(positions):
            raise ValueError('Each staged tip needs exactly one target position')
        planner = HamiltonMultichannel()
        channels = profile.available_channels or (profile.channel_index,)
        batches, current = [], []
        for fragment, position in zip(fragments, positions):
            candidate = self.move_tip_to_support(fragment, position, channels[len(current)])
            proposed = (*current, candidate)
            if current and not all(planner.check_phase(tuple((f, f.actions[i]) for f in proposed), profile)
                                   for i in (0, 1)):
                batches.append(tuple(current)); current = []
                candidate = self.move_tip_to_support(fragment, position, channels[0])
            current.append(candidate)
            if len(current) == len(channels):
                batches.append(tuple(current)); current = []
        if current:
            batches.append(tuple(current))
        return tuple(ChannelPhase(tuple((f, f.actions[i]) for f in group), purpose='tip_staging')
                     for group in batches for i in (0, 1))

    def candidates(self, fragments, profile, selection):
        cap = profile.head96
        if not cap or not fragments or any(tuple(a.native_action for a in f.actions) !=
                                          ('tip_pickup', 'aspirate', 'dispense', 'tip_eject') for f in fragments):
            return ()
        planner = HamiltonMultichannel()
        source = [planner.action_position(f, f.actions[1]) for f in fragments]
        grid = cap.grids.get(source[0].labware_id, {})
        if any(p.labware_id != source[0].labware_id or p.position not in grid for p in source):
            return ()
        lanes = [grid[p.position] for p in source]
        if len(set(lanes)) != len(lanes):
            return ()
        choices = []
        for rack in cap.staging_supports:
            # Empty means a confirmed empty support, not absent inventory data.
            if cap.supports.get(rack) != [] and cap.supports.get(rack) != ():
                continue
            inverse = {lane: pos for pos, lane in cap.grids[rack].items()}
            positions = tuple(HamiltonLiquidPosition(rack, inverse[lane]) for lane in lanes)
            prepared = tuple(replace(f, sequences=tuple(replace(s, position=p) if s.symbol.startswith('tip') else s
                             for s in f.sequences)) for f, p in zip(fragments, positions))
            trial = replace(profile, tip_positions=positions, head96=replace(cap,
                supports={**cap.supports, rack: [p.position for p in positions]}))
            phases = selection.candidate(prepared, trial, staged=True)
            if phases:
                choices.append(self.plan_tip_moves(fragments, positions, profile) + phases)
        return tuple(choices)
