"""Choose between legal channel batches and an equal-volume CO-RE 96 stroke."""
from dataclasses import dataclass, replace
from math import isclose, isfinite
from ...models import MethodPreparationError
from .multichannel import ChannelPhase, HamiltonMultichannel

CYCLE = ('tip_pickup', 'aspirate', 'dispense', 'tip_eject')


@dataclass(frozen=True)
class Head96Capability:
    liquid_class: str
    minimum: float
    maximum: float
    # A partial pickup is possible from a staged support with known occupied positions.
    supports: dict
    windows: tuple
    grids: dict
    head_change_cost: float

    @classmethod
    def from_station(cls, settings, execution, placements, windows):
        if not settings or not windows:
            return None
        from ...labware_profiles.catalogue import LabwareProfiles
        catalogue = LabwareProfiles()
        grids = {}
        tip = execution['tips']['labware']
        model = next(p.model for p in placements if p.name == tip)
        change_cost = settings.get('head_change_cost', 1)
        if type(change_cost) not in (int, float) or not isfinite(change_cost) or change_cost < 0:
            raise MethodPreparationError('HAM_HEAD96_PROFILE_INVALID', 'Head change cost must be non-negative')
        settings = settings.get('tip_models', {}).get(model, {})
        liquid = settings.get('liquid_classes', {}).get(execution['liquid_class'])
        if not liquid:
            return None
        low, high = settings['volume_range_uL']
        if not all(type(v) in (float, int) and isfinite(v) for v in (low, high)) or not 0 < low <= high:
            raise MethodPreparationError('HAM_HEAD96_PROFILE_INVALID', 'Invalid tip volume range')
        for p in placements:
            if len(p.positions) != 96 or p.angle_deg % 360:
                continue
            try:
                record = catalogue.record(p.definition)
            except KeyError:
                continue
            grid = record.get('rack', {}).get('grid', {})
            if tuple(grid.get('size', ())) == (8, 12) and all(isclose(v, 9.0) for v in grid['pitch_mm']):
                grids[p.name] = {well: index for index, well in enumerate(p.positions)}
        return cls(liquid, low, high, settings.get('prepared_tip_supports', {}), tuple(map(tuple, windows)), grids, change_cost)


@dataclass(frozen=True)
class HeadChoice:
    batches: tuple
    phases: tuple


def pickup_strip(tips):
    """Classify a contiguous strip of complete columns or rows of a 96-position rack."""
    for axis, width in [('columns', 8), ('rows', 12)]:
        indices = sorted({i // 8 if axis == 'columns' else i % 8 for i in tips})
        if indices and len(set(tips)) == width * (indices[-1] - indices[0] + 1):
            return axis
    return None


def translated_grid(tips, wells):
    return len({(well % 8 - tip % 8, well // 8 - tip // 8) for tip, well in zip(tips, wells)}) == 1


class HamiltonHeadSelection:
    def candidate(self, fragments, profile):
        cap = profile.head96
        if not cap or profile.monitoring.enabled or not 1 < len(fragments) <= 96:
            return ()
        if any(f.pipette_traverse or tuple(a.native_action for a in f.actions) != CYCLE for f in fragments):
            return ()
        planner = HamiltonMultichannel()
        volume = fragments[0].actions[1].stroke.volume_uL
        if not cap.minimum <= volume <= cap.maximum:
            return ()
        # Individual liquid-level sensing, pressure monitoring and touch-off cannot
        # silently become a shared head setting. All remaining arguments must agree.
        for phase in (1, 2):
            keys = set()
            for f in fragments:
                a = f.actions[phase]
                if a.stroke.volume_uL != volume:
                    return ()
                params = {p.name:p.value for p in a.arguments}
                if any(params.get(k, 0) for k in ('pressureLLD','capacitiveLLD','touchOff','zMoveAfterStep')):
                    return ()
                keys.add(tuple((k,v) for k,v in params.items() if not k.endswith('Sequence')
                               and k not in ('channelVariable','volumeArray')))
            if len(keys) != 1:
                return ()
        lanes = []
        labwares = []
        for phase in range(3):
            positions = [planner.action_position(f, f.actions[phase]) for f in fragments]
            rack = positions[0].labware_id
            grid = cap.grids.get(rack, {})
            if any(p.labware_id != rack or p.position not in grid for p in positions):
                return ()
            labwares.append(rack)
            lanes.append(tuple(grid[p.position] for p in positions))
        tips, source, target = lanes
        # A partial pattern may be translated on either plate. Every nozzle
        # must preserve the same row and column displacement, including wraparound.
        if (len(set(tips)) != len(tips) or not translated_grid(tips, source) or not translated_grid(tips, target)
                or (labwares[1] == labwares[2] and set(source) & set(target))):
            return ()
        if len(tips) < 96:
            # A reservation is not evidence that the other holes physically are empty.
            occupied = cap.supports.get(labwares[0], ())
            reserved_from = min(f.actions[0].stroke.tip_index for f in fragments)
            available = {p.position for p in profile.tip_positions[reserved_from:] if p.labware_id == labwares[0]}
            if available != set(occupied):
                return ()
            grid = cap.grids[labwares[0]]
            if any(p not in grid for p in occupied) or {grid[p] for p in occupied} != set(tips):
                return ()
            if not pickup_strip(tips):
                return ()
        ordered = sorted(zip(tips, fragments), key=lambda lane: lane[0])
        return tuple(ChannelPhase(tuple((f, replace(f.actions[i], channel_index=lane+1))
                                        for lane,f in ordered), head96=True) for i in range(4))

    def choose(self, fragments, profile):
        from .channel_batch_emission import HamiltonChannelBatchEmission
        planner = HamiltonMultichannel()
        groups = HamiltonChannelBatchEmission.statement_groups(profile.channel_batches)
        by_step = {f.plan.step_id:f for f in fragments}
        regular, members = [], []
        for group in groups:
            ids = dict.fromkeys(m['step_id'] for b in group for m in b)
            selected = tuple(by_step[key] for key in ids)
            phases = planner.build_phase_batches(selected, replace(profile, channel_batches=group))
            regular.append(HeadChoice(group, phases))
            members.append(selected)
        cap = profile.head96
        if not cap:
            return regular
        window = {step:i for i, steps in enumerate(cap.windows) for step in steps}
        # Dynamic programming. A head change is charged in native-call equivalents.
        # Compare (total cost, number of switches) to retain the current head on a tie.
        best = {(len(groups), head): (0, 0) for head in (False, True)}
        links = {}
        for start in reversed(range(len(groups))):
            options = [(start+1, False, regular[start])]
            candidate_fragments, batches = [], []
            group_id = window.get(members[start][0].plan.step_id)
            for end in range(start, len(groups)):
                fs = members[end]
                if (group_id is None or any(window.get(f.plan.step_id) != group_id for f in fs)
                        or len(candidate_fragments)+len(fs) > 96):
                    break
                candidate_fragments.extend(fs)
                batches.extend(groups[end])
                phases = self.candidate(candidate_fragments, profile)
                if phases:
                    options.append((end+1, True, HeadChoice(tuple(batches), phases)))
            for previous in (False, True):
                for following, head, choice in options:
                    future, switches = best[following, head]
                    switch = previous != head
                    score = (len(choice.phases) + cap.head_change_cost * switch + future, switches + switch)
                    if (start, previous) not in best or score < best[start, previous]:
                        best[start, previous] = score
                        links[start, previous] = following, head, choice
        result = []
        index, head = 0, False
        while index < len(groups):
            index, head, choice = links[index, head]
            result.append(choice)
        return result
