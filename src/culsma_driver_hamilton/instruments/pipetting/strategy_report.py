"""Report the planned positioning and travel without choosing or overriding them."""
import json
from dataclasses import asdict, replace
from hashlib import sha256

from ...action_results import HamiltonModuleReport
from ...models import MethodArtifact


class StrategyReport:
    """Expose the planned providers through the existing action report contract."""

    def select_aspiration(self, context):
        return None

    def lower(self, fragments, profile):
        return fragments, profile

    @staticmethod
    def aspiration(decision):
        if decision.mode == 'detected':
            return dict(mode='detected', selection='after_detection',
                        candidate_modes=sorted({b.decision.mode for b in decision.bands}))
        return dict(mode=decision.mode,
                    selection='hamilton' if decision.uses_following else 'culsma')

    @classmethod
    def draw(cls, action):
        decision = action.stroke.aspiration
        if decision is not None:
            return cls.aspiration(decision)
        # Direct compilation without a projected liquid inventory keeps explicit station settings.
        args = {a.name: a.value for a in action.arguments}
        if args['capacitiveLLD'] and args['liquidFollowing']:
            return dict(mode='capacitive', selection='hamilton')
        return dict(mode='fixed', selection='station')

    def finish(self, result):
        steps = []
        for fragment in result.fragments:
            draws = []
            for action in fragment.actions:
                if action.native_action != 'aspirate':
                    continue
                draw = dict(stroke_id=action.stroke.action_id, **self.draw(action))
                if action.source_members:
                    draw['member_step_ids'] = [m[0] for m in action.source_members]
                draws.append(draw)
            travel = fragment.pipette_traverse
            steps.append(dict(step_id=fragment.plan.step_id, aspiration=draws,
                              travel='culsma' if travel else 'hamilton',
                              required_travel=asdict(travel) if travel else None))
        # Shared arms may take a higher route than one step requires.
        raw = json.dumps(dict(scope='per_step_plan', steps=steps), sort_keys=True).encode()
        artifact = MethodArtifact('pipetting-strategies.json', 'application/json', raw, sha256(raw).hexdigest())
        return replace(result, artifacts=(*result.artifacts, artifact),
                       reports=(*result.reports, HamiltonModuleReport('pipetting_strategies', artifact)))
