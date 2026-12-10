"""Hamilton phase compatibility and lowering of OS-owned channel batches."""
from dataclasses import dataclass, replace
from math import cos, sin, radians
from culsma_driver_hamilton.models import MethodPreparationError


@dataclass(frozen=True)
class ChannelPhase:
    members: tuple  # (fragment, action); each preserves original statement/stroke identity
    head96: bool = False
    purpose: str = "transfer"
    full_pickup_positions: tuple = ()


class HamiltonMultichannel:
    def mix_tip_predecessors(self, transfers, order, profile, traverses):
        """Retain one tip per lane across consecutive mixes of the same well."""
        intents={t.step_id:t for t in transfers}
        assignments={m['step_id']:m['channel'] for batch in profile.channel_batches for m in batch}
        previous, predecessors={},{}
        for step in order:
            intent=intents.get(step)
            if intent is None:
                previous.clear()  # A non-transfer operation is an explicit barrier.
                continue
            channel=assignments.get(step,profile.channel_index)
            prior=previous.pop(channel,None)
            if (len(intent.aliquots)!=1 or intent.requirements or intent.constraint_options
                    or intent.environment_requirements):
                continue
            mix=intent.self_transfer_policy=='pipette_mix' and intent.aliquots[0].source==intent.target
            if mix and prior and prior.target==intent.target:
                predecessors[step]=prior.step_id
            if mix or (profile.mix_with_dispense_tip and intent.self_transfer_policy is None):
                previous[channel]=intent
        return predecessors

    def channels(self, configuration):
        channel = configuration['execution']['channel']
        installed = tuple(channel.get('installed_indices', (channel['index'],)))
        available = tuple(channel.get('available_indices', installed))
        if (not installed or len(set(installed)) != len(installed)
                or any(type(c) is not int or not 1 <= c <= 8 for c in installed)
                or not available or any(type(c) is not int for c in available)
                or len(set(available)) != len(available) or not set(available) <= set(installed)):
            raise MethodPreparationError('HAM_CHANNEL_CAPABILITY_INVALID', 'Declare installed and available channel indices')
        return {'installed': installed, 'available': available, 'basis': 'station_configuration', **({'head96': True} if channel.get('head96') else {})}

    def coordinates(self, placements):
        """Use product geometry and placement rotation, never infer spacing from well labels."""
        from culsma_driver_hamilton.labware_profiles.catalogue import LabwareProfiles
        profiles, result = LabwareProfiles(), []
        for placement in placements:
            if not placement.positions:
                continue
            try:
                record = profiles.record(placement.definition)
            except KeyError:
                continue  # Missing geometry permits scalar execution, not assumed parallelism.
            rack = record.get('rack', {})
            grid = rack.get('grid')
            explicit = rack.get('positions', [])
            for i, position in enumerate(placement.positions):
                if grid:
                    rows, _ = grid['size']; dx, dy = grid['pitch_mm']
                    x, y = (i // rows) * dx, -(i % rows) * dy
                else:
                    point = next((p for p in explicit if str(p[0]) == position), None)
                    if point is None:
                        continue
                    x, y = point[1:3]
                angle = radians(placement.angle_deg)
                result.append((placement.name, position, placement.x_mm+x*cos(angle)-y*sin(angle),
                               placement.y_mm+x*sin(angle)+y*cos(angle)))
        return tuple(result)

    def assign_action_channels(self, fragment, profile):
        rows=[m for batch in profile.channel_batches for m in batch if m['step_id']==fragment.plan.step_id]
        actions=[]
        for action in fragment.actions:
            member=next(m for m in rows if m.get('aliquot_index',action.stroke.aliquot_index)==action.stroke.aliquot_index)
            channel=member['channel']
            mask=''.join('1' if c==channel else '0' for c in range(1,9))
            actions.append(replace(action,channel_index=channel,arguments=tuple(
                replace(a,value=mask) if a.name=='channelVariable' else a for a in action.arguments)))
        return replace(fragment,actions=tuple(actions))

    def assign_shared_source_access_point(self, fragment, profile):
        """Different reservoir access points address the same liquid inventory."""
        sequences = []
        for binding in fragment.sequences:
            position = binding.position
            if binding.symbol.startswith('source') and position.labware_id in profile.shared_liquid_labwares:
                channel = next(a.channel_index for a in fragment.actions if a.stroke_index == binding.stroke_index)
                points = [p for p in profile.position_coordinates if p[0] == position.labware_id]
                if len(points) >= channel:
                    position = replace(position, position=points[channel-1][1])
            sequences.append(replace(binding, position=position))
        return replace(fragment, sequences=tuple(sequences))

    def action_position(self, fragment, action):
        prefix = {'tip_pickup':'tip', 'aspirate':'source', 'dispense':'target', 'tip_eject':'waste'}[action.native_action]
        return next(b.position for b in fragment.sequences if b.symbol == f'{prefix}{action.stroke_index}')

    def check_phase(self, members, profile):
        if len(members) == 1:
            return True
        channels = [a.channel_index for _, a in members]
        if len(set(channels)) != len(channels):
            return False
        kind = members[0][1].native_action
        if any(a.native_action != kind for _, a in members):
            return False
        models = {f.plan.payload.planning_context.tip_capabilities[a.stroke.tip_index].model
                  for f, a in members if f.plan.payload.planning_context.tip_capabilities}
        if len(models) > 1:
            return False
        # The pinned SDK wrappers have shared scalar parameters; differing values form
        # separate phase calls, without losing the batch's held-tip/channel identity.
        ignored = {'channelVariable', 'volumeArray', 'tipSequence', 'aspirateSequence', 'dispenseSequence', 'wasteSequence'}
        keys = [tuple((a.name, a.value) for a in action.arguments if a.name not in ignored) for _, action in members]
        if any(k != keys[0] for k in keys[1:]):
            return False
        coords = {(p[0],p[1]):p[2:] for p in profile.position_coordinates}
        ordered = sorted(members, key=lambda member: member[1].channel_index)
        points = []
        for fragment, action in ordered:
            pos = self.action_position(fragment, action)
            point = coords.get((pos.labware_id,pos.position))
            if point is None:
                return False
            points.append((action.channel_index, *point))
        if max(p[1] for p in points) - min(p[1] for p in points) > 0.01:
            return False
        return all(a[2]-b[2] >= (b[0]-a[0])*profile.channel_pitch_mm-0.01 for a,b in zip(points,points[1:]))

    def build_phase_batches(self, fragments, profile):
        by_step = {f.plan.step_id:f for f in fragments}
        from collections import Counter
        requested=[]
        for batch in profile.channel_batches:
            for member in batch:
                fragment=by_step.get(member['step_id'])
                if fragment is None:
                    raise MethodPreparationError('HAM_CHANNEL_BATCH_COVERAGE_INVALID','Unknown member')
                requested.extend((fragment.plan.step_id,a.stroke.action_id,a.native_action) for a in fragment.actions
                    if member.get('aliquot_index',a.stroke.aliquot_index)==a.stroke.aliquot_index)
        expected=[(f.plan.step_id,a.stroke.action_id,a.native_action) for f in fragments for a in f.actions]
        if Counter(requested)!=Counter(expected):
            raise MethodPreparationError('HAM_CHANNEL_BATCH_COVERAGE_INVALID','Every original action must occur exactly once')
        phases = []
        for batch in profile.channel_batches:
            lanes = [[(by_step[m['step_id']], a) for a in by_step[m['step_id']].actions
                      if m.get('aliquot_index',a.stroke.aliquot_index)==a.stroke.aliquot_index] for m in batch]
            lanes = [lane for lane in lanes if lane]
            if len({lane[0][1].channel_index for lane in lanes}) != len(lanes):
                # Explicit reuse of a channel must finish its current tip cycle
                # before starting another lane. Raised travel does not change IDs.
                phases.extend(ChannelPhase((pair,)) for lane in lanes for pair in lane)
                continue
            sizes = [len(lane) for lane in lanes]
            while any(lanes):
                # A round completes each stroke's pickup, aspiration, dispense and
                # ejection before advancing another stroke. This keeps independent
                # lanes ready together even when one side requires scalar calls.
                heads = [(i,lane[0]) for i,lane in enumerate(lanes) if lane]
                first_index, first = min(heads, key=lambda pair: (
                    sizes[pair[0]]-len(lanes[pair[0]]), pair[0]))
                selected, indices = [first], [first_index]
                for i, head in heads:
                    if i != first_index and self.check_phase((*selected,head),profile):
                        selected.append(head);indices.append(i)
                phases.append(ChannelPhase(tuple(sorted(selected,key=lambda p:p[1].channel_index))))
                for i in indices:
                    lanes[i].pop(0)
        return tuple(phases)

    def execution_summary(self, source, artifacts=()):
        """Count emitted SDK work, not Python simulation wall time."""
        import re
        functions={
            'Channel_TipPickUp_001':'tip_pickup',
            'Channel_Aspirate_002':'aspirate',
            'Channel_Dispense_002':'dispense',
            'Channel_TipOrNeedleEject_001':'tip_eject',
        }
        calls={kind:0 for kind in functions.values()}
        channel_actions={kind:0 for kind in functions.values()}
        parallel=0
        from culsma_driver_hamilton.instruments.pipetting.head96_emission import FUNCTIONS
        functions.update({name: kind for kind, name in FUNCTIONS.items()})
        functions.update(dict.fromkeys(('Head96PickUpPartial','Head96PickUpRows'), 'tip_pickup'))
        head96_calls = 0
        aspiration_batches = []
        for line in source.splitlines():
            call=re.match(r'stepResults = CulsmaPipetting::(\w+)\(',line)
            if call and call[1] in functions:
                head96_calls += call[1].startswith('Head96')
                mask=re.search(r'"([01]{8}|[01]{96})"',line)
                active=mask[1].count('1') if mask else 0
                kind=functions[call[1]]
                if kind == 'aspirate':
                    aspiration_batches.append({'head':'CO-RE 96' if call[1].startswith('Head96') else 'independent',
                                               'positions':active})
                calls[kind]+=1
                channel_actions[kind]+=active
                parallel+=active>1
        import json
        selection = None
        for artifact in artifacts:
            if artifact.name == 'pipetting-monitoring.json':
                selection = json.loads(artifact.content).get('head_selection')
                break
        estimates = [c['estimated_seconds'] for c in selection['choices']] if selection else []
        estimated = sum(estimates) if estimates and all(t is not None for t in estimates) else None
        return {'head_selection': selection, 'estimated_duration_seconds': estimated, 'basis':'emitted_sdk_calls','native_calls':calls,'channel_actions':channel_actions,
                'parallel_calls':parallel,'tips_picked':channel_actions['tip_pickup'],
                'raised_transit_calls':source.count('CulsmaPipetting::MountedTraverse('),
                'raised_retraction_calls':source.count('CulsmaPipetting::MountedRetract('),
                'duration_seconds':None, **({'head96_calls':head96_calls,'aspiration_batches':aspiration_batches} if head96_calls else {})}

    def merged_arguments(self, phase, index):
        _, first = phase.members[0]
        channels = {action.channel_index for _,action in phase.members}
        arguments = []
        for arg in first.arguments:
            if arg.name == 'channelVariable':
                arg=replace(arg,value=''.join('1' if c in channels else '0' for c in range(1,9)))
            elif arg.name.endswith('Sequence'):
                arg=replace(arg,value=f'channelPositions{index}')
            elif arg.name == 'volumeArray':
                arg=replace(arg,value=f'channelVolumes{index}')
            arguments.append(arg)
        return replace(first,arguments=tuple(arguments))
