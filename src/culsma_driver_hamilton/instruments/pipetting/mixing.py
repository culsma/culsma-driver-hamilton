"""Lower compatible same-well cycles to native pre-mix with zero final draw.

The native cycle is aspiration plus dispense. mixPosition is an additional
DOWNWARD offset, not a height above the bottom: keep it zero at the selected
fixed height. This module never changes the source plans or tip allocation.
"""
from dataclasses import replace
from hashlib import sha256
import json

from culsma_driver_hamilton.models import MethodArtifact


class HamiltonContinuousMixing:
    # Native channel mixing field, not a protocol repetition limit. Longer runs
    # retain all cycles in successive calls (with normal travel between calls).
    # https://labautomation.io/t/mixing-on-hamilton-starlet-venus-6/5954
    maximum_cycles = 99

    def select_aspiration(self, context):
        if not self.supports(context.plan, context.profile):
            return None
        return MixingHeightSelection().select_stroke(context.plan, context.profile, context.profiles,
                                                    context.before, context.support)

    def finish(self, result):
        from .compilation_models import HamiltonModuleReport
        artifact = self.report(result.fragments)
        return self.expand_source_mapping(replace(result,
            artifacts=(*result.artifacts, artifact),
            reports=(*result.reports, HamiltonModuleReport('continuous_mixing', artifact))))

    def supports(self, plan, profile):
        """Share native-mix scope between height selection and action lowering."""
        from .monitoring import AspirationMonitoring
        if (profile.monitoring.aspiration != AspirationMonitoring.DISABLED
                or plan.payload.tip_policy != 'same_well_mix' or len(plan.payload.strokes) != 1):
            return False
        stroke, = plan.payload.strokes
        if stroke.source != stroke.target:
            return False
        return not profile.channel_batches or any(
            len(batch) == 1 and batch[0]['step_id'] == plan.step_id for batch in profile.channel_batches)

    def eligible(self, fragment):
        plan = fragment.plan
        if plan.payload.tip_policy != 'same_well_mix' or len(plan.payload.strokes) != 1:
            return False
        stroke = plan.payload.strokes[0]
        if stroke.source != stroke.target:
            return False
        action = next((a for a in fragment.actions if a.native_action == 'aspirate'), None)
        if action is None:
            return False
        args = {a.name: a.value for a in action.arguments}
        decision = stroke.aspiration
        if decision is not None and decision.mode == 'detected':
            return bool(decision.bands) and all(b.decision.mode == 'fixed' for b in decision.bands)
        return (args['aspirateMode'] == 0 and args['capacitiveLLD'] == 0
                and args['pressureLLD'] == 0 and args['liquidFollowing'] == 0)

    def compatible(self, previous, following):
        left, right = previous.plan.payload.strokes[0], following.plan.payload.strokes[0]
        a = next(a for a in previous.actions if a.native_action == 'aspirate')
        b = next(a for a in following.actions if a.native_action == 'aspirate')
        ignored = {'volumeArray', 'aspirateSequence'}
        return (not left.eject and not right.pickup and left.tip_index == right.tip_index
                and left.source == right.source and left.volume_uL == right.volume_uL
                and previous.pipette_traverse == following.pipette_traverse
                and a.channel_index == b.channel_index and a.function_name == b.function_name
                and tuple((p.name, p.value) for p in a.arguments if p.name not in ignored)
                == tuple((p.name, p.value) for p in b.arguments if p.name not in ignored))

    def groups(self, fragments, profile):
        """Consume planned order and tip continuity, without re-reading the program.

        The planner breaks tip reuse at non-transfer operations. compatible()
        requires the same continuously held tip, so omitted operations remain
        barriers even though fragments contain only transfers.
        """
        groups, current = [], []
        for fragment in fragments:
            eligible = self.supports(fragment.plan, profile) and self.eligible(fragment)
            if current and (not eligible or len(current) == self.maximum_cycles
                            or not self.compatible(current[-1], fragment)):
                groups.append(tuple(current))
                current = []
            if eligible:
                current.append(fragment)
        if current:
            groups.append(tuple(current))
        return tuple(groups)

    def lower(self, fragments, profile):
        """Preserve every plan; only replace its native actions and main-volume arrays."""
        groups = self.groups(fragments, profile)
        if not groups:
            return tuple(fragments), profile
        replacements = {}
        for group in groups:
            first = group[0]
            members = tuple((f.plan.step_id, f.plan.span, f.plan.payload.strokes[0].action_id,
                             f.plan.payload.strokes[0].aliquot_index) for f in group)
            for fragment in group:
                actions = []
                for action in fragment.actions:
                    if action.native_action == 'aspirate' and fragment is first:
                        values = {'mixCycles': len(group), 'mixVolume': action.stroke.volume_uL,
                                  'mixPosition': 0}
                        fields = (('purpose', 'continuous_mix'), ('mix_cycles', len(members)),
                                  ('member_step_ids', tuple(s for s, *_ in members)), ('main_aspiration_uL', 0),
                                  ('per_cycle_completion_observed', False), ('verification_status', 'completed'))
                        actions.append(replace(action, source_members=members, main_volume_uL=0,
                            report_fields=fields, arguments=tuple(
                            replace(p, value=values[p.name], origin='native_same_well_mix:' + p.name)
                            if p.name in values else p for p in action.arguments)))
                    elif action.native_action not in ('aspirate', 'dispense'):
                        actions.append(action)
                replacements[fragment.plan.step_id] = replace(fragment, actions=tuple(actions),
                    required_functions=tuple(dict.fromkeys(a.function_name for a in actions)),
                    volume_arrays=tuple(replace(a, values_uL=(0,) * 16) for a in fragment.volume_arrays))
        # Use the existing grouped-step receipt machinery for both standalone
        # methods and OS batches. A failed native group confirms no member cycle.
        batches = profile.channel_batches or tuple(
            ({'step_id': f.plan.step_id, 'channel': profile.channel_index},) for f in fragments)
        heads = {g[0].plan.step_id: tuple(f.plan.step_id for f in g) for g in groups}
        by_id = {m['step_id']: m for b in batches for m in b}
        followers = {s for members in heads.values() for s in members[1:]}
        merged = []
        for batch in batches:
            if len(batch) == 1 and batch[0]['step_id'] in followers:
                continue
            if len(batch) == 1 and batch[0]['step_id'] in heads:
                merged.append(tuple(by_id[s] for s in heads[batch[0]['step_id']]))
            else:
                merged.append(batch)
        return tuple(replacements.get(f.plan.step_id, f) for f in fragments), replace(profile, channel_batches=tuple(merged),
            monitoring=replace(profile.monitoring, native_results=True))

    def expand_source_mapping(self, result):
        by_action = {a.stroke.action_id: a for f in result.fragments for a in f.actions if a.source_members}
        rows = []
        for row in result.source_mapping:
            action = by_action.get(row.stroke_id) if row.native_action == 'aspirate' and row.purpose != 'mix_cycle' else None
            if action is None:
                rows.append(row)
            else:
                rows.extend(replace(row, step_id=step, span=span, stroke_id=stroke,
                                    aliquot_index=aliquot, purpose='mix_cycle')
                            for step, span, stroke, aliquot in action.source_members)
        return replace(result, source_mapping=tuple(rows))

    def report(self, fragments):
        groups = []
        covered = set()
        for fragment in fragments:
            for action in fragment.actions:
                if action.source_members:
                    members = [s for s, *_ in action.source_members]
                    covered.update(members)
                    groups.append(dict(step_ids=members, cycles=len(members), volume_uL=action.stroke.volume_uL,
                                       main_aspiration_uL=0, function=action.function_name,
                                       channel=action.channel_index, volume_measured=False))
        fallback = [f.plan.step_id for f in fragments
                    if f.plan.payload.tip_policy == 'same_well_mix' and f.plan.step_id not in covered]
        raw = json.dumps(dict(schema='hamilton_continuous_mix_v1', groups=groups,
                             ordinary_cycle_step_ids=fallback), sort_keys=True).encode()
        return MethodArtifact('continuous-mixing.json', 'application/json', raw, sha256(raw).hexdigest())


class MixingHeightSelection:
    """Reuse aspiration geometry for the lowest-volume part of each full cycle."""

    def select_stroke(self, plan, profile, profiles, before, support):
        """Resolve existing geometry for an eligible single-stroke mix."""
        from .aspiration.geometry import Geometry, number
        from culsma_driver_hamilton.models import MethodPreparationError
        stroke, = plan.payload.strokes
        context = plan.payload.planning_context
        position = stroke.source
        tip = profile.tip_positions[stroke.tip_index]
        record = profiles.resolve(position.labware_id, tip.labware_id, context.channel_id,
                                  stroke.liquid_class or context.liquid_class, support)
        if record is None:
            return None
        if position.position not in record['container']['positions']:
            raise MethodPreparationError('HAM_ASPIRATION_INPUT_UNKNOWN',
                                         f'{position.labware_id}/{position.position}: missing position')
        geometry = Geometry.from_records(record['container'], record['tip'])
        return self.select(geometry, record['limits'], before, number(stroke.volume_uL), record['evidence'])

    def select(self, geometry, limits, before, amount, evidence):
        from .aspiration.selection import AspirationMethodSelector
        from .aspiration.detected import DetectedSourceDecision, compile_volume_bands
        fixed_limits = {k: v for k, v in limits.items() if k != 'capacitive'}
        if 'fixed' not in fixed_limits:
            return None
        if before is None:
            if not limits.get('capacitive'):
                return None
            bands = tuple(b for b in compile_volume_bands(geometry, fixed_limits, amount, evidence)
                          if b.decision.mode == 'fixed')
            return DetectedSourceDecision(geometry, bands, evidence) if bands else None
        decision = AspirationMethodSelector().select(geometry, fixed_limits, before, amount, evidence)
        # Aspirate-all is a different semantic operation: never use it for the
        # zero final draw. Keep the existing ordinary-cycle path for that case.
        return decision if decision is not None and decision.mode == 'fixed' else None
