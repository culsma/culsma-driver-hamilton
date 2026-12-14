"""Hamilton-specific command projection. No client or connection during preparation."""
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
from decimal import Decimal
import json

from ...diagnostics.definitions import HamiltonDiagnosticCode
from ...instruments.pipetting.bundle import HamiltonProgramBundleInteractor
from ...instruments.pipetting.compilation_models import HamiltonCompilationResult
from ...instruments.pipetting.head_selection import HamiltonHeadSelection
from ...instruments.pipetting.multichannel import HamiltonMultichannel, ChannelPhase
from ...instruments.pipetting.lowering import HamiltonActionLowering
from ...instruments.pipetting.monitoring import AspirationMonitoring
from ...models import MethodArtifact, MethodPreparationError


def unsupported(detail):
    raise MethodPreparationError(HamiltonDiagnosticCode.SDK_PLAN.value, detail)


class PythonSdkPlan:
    entrypoint = 'hamilton-python-sdk.json'
    schema = 'hamilton_python_sdk_v1'

    @staticmethod
    def decimal_text(value):
        if not isinstance(value, Decimal):
            raise TypeError(type(value).__name__)
        return str(value)

    @staticmethod
    def command(fragment, action):
        stroke = action.stroke
        kind = action.native_action
        args = {arg.name: arg.value for arg in action.arguments}
        position = HamiltonMultichannel().action_position(fragment, action)
        members = [{'step_id': step, 'stroke_id': identity, 'aliquot_index': aliquot,
                    'span': asdict(span) if span else None}
                   for step, span, identity, aliquot in action.source_members]
        command = dict(kind=kind, channel=action.channel_index, step_id=fragment.plan.step_id,
                       stroke_id=stroke.action_id, aliquot_index=stroke.aliquot_index,
                       position=dict(labwareId=position.labware_id, wellId=position.position))
        if fragment.plan.span is not None:
            command['span'] = asdict(fragment.plan.span)
        if members:
            command.update(members=members, per_cycle_completion_observed=False)
        if kind in ('aspirate', 'dispense'):
            if args.get('zMoveAfterStep', 0) != 0:
                unsupported('Explicit post-dispense travel has no Python SDK binding')
            command.update(volume_uL=action.native_volume_uL, liquid_class=args['liquidClass'])
            command['settings'] = {a.name: a.value for a in action.arguments
                                   if a.kind == 'number' and a.name not in
                                   ('sequenceCounting', 'channelUse', 'zMoveAfterStep')}
            if 'livePolicy' in args:
                command['detection'] = asdict(stroke.aspiration)
        return command

    @classmethod
    def encode(cls, fragments, profile):
        if profile.monitoring.aspiration != AspirationMonitoring.DISABLED:
            unsupported('MAD monitoring has no verified Python SDK equivalent')
        from .mounted import MountedTravelCommand
        from ...instruments.pipetting.traverse_models import PipetteTraverse
        if profile.channel_batches:
            choices = HamiltonHeadSelection().choose(fragments, profile)
            groups = []
            for choice in choices:
                travel = PipetteTraverse.shared_arm(choice.phases)
                groups.extend((phase, travel) for phase in choice.phases)
        else:
            groups = [(ChannelPhase(((f, a),)), f.pipette_traverse) for f in fragments for a in f.actions]
        from .head96 import Head96Command
        staged = set()
        phases = []
        for phase, travel in groups:
            rows = [cls.command(f, a) for f, a in phase.members]
            if phase.purpose == 'tip_staging':
                staged.update((r['step_id'], r['stroke_id'].removesuffix(':stage')) for r in rows)
            if phase.head96:
                if travel:
                    unsupported('Mounted travel is only available to independent channels')
                Head96Command.project(phase, profile, rows, staged)
            phases.extend(MountedTravelCommand.project(rows, travel))
        return cls.artifact([f.plan.step_id for f in fragments], phases, profile.layout.sha256)

    @staticmethod
    def members(phase):
        return {member['step_id'] for cmd in phase for member in cmd.get('members', [cmd])}

    @classmethod
    def artifact(cls, steps, phases, layout_sha256):
        covered = {step for phase in phases for step in cls.members(phase)}
        if not phases or any(not phase for phase in phases) or covered != set(steps):
            unsupported('Incomplete SDK statement coverage')
        data = dict(schema=cls.schema, steps=steps, phases=phases, layout_sha256=layout_sha256)
        raw = json.dumps(data, sort_keys=True, allow_nan=False, default=cls.decimal_text).encode()
        return MethodArtifact(cls.entrypoint, 'application/json', raw, sha256(raw).hexdigest())

    @classmethod
    def read(cls, artifacts):
        entries = [a for a in artifacts if a.name == cls.entrypoint]
        if len(entries) != 1 or sha256(entries[0].content).hexdigest() != entries[0].sha256:
            unsupported('Missing or changed SDK plan')
        plan = json.loads(entries[0].content)
        if plan['schema'] != cls.schema:
            unsupported('Unexpected SDK command schema')
        return plan

    @classmethod
    def summary(cls, artifacts):
        from .channels import ChannelPhaseCommand
        from .head96 import Head96Command
        kinds = (*ChannelPhaseCommand.kinds, *Head96Command.kinds)
        all_phases = cls.read(artifacts)['phases']
        phases = [p for p in all_phases if p[0]['kind'] in kinds]
        calls = Counter(phase[0]['kind'].removeprefix('mph96_') for phase in phases)
        fresh = sum(c['kind'].removeprefix('mph96_') == 'tip_pickup' and c.get('fresh_tip', True)
                    for phase in phases for c in phase)
        actions = Counter(cmd['kind'].removeprefix('mph96_') for phase in phases for cmd in phase)
        calls['detect_liquid_level'] = sum('detection' in phase[0] for phase in phases)
        actions['detect_liquid_level'] = sum('detection' in cmd for phase in phases for cmd in phase)
        return dict(basis='python_sdk_plan', native_calls=dict(calls), channel_actions=dict(actions),
                    parallel_calls=sum(len(phase) > 1 for phase in phases),
                    tips_picked=fresh, head96_calls=sum(p[0]['kind'].startswith('mph96_') for p in phases), duration_seconds=None,
                    estimated_duration_seconds=None, head_selection=None,
                    raised_transit_calls=sum(p[0]['kind']=='mounted_traverse' for p in all_phases),
                    raised_retraction_calls=sum(p[0]['kind']=='mounted_retract' for p in all_phases))


class PythonSdkEmitter(HamiltonActionLowering):
    def emit(self, plans, profile, libraries, final_context, traverses=None):
        fragments, profile = self.lower(plans, profile, final_context, traverses)
        plan = PythonSdkPlan.encode(fragments, profile)
        result = HamiltonCompilationResult(plan.name, profile.environment_id,
            (plan, profile.layout, *profile.resources), plans, (), final_context, profile, tuple(fragments))
        return self.action_modules.finish(result)


class PythonSdkBundle(HamiltonProgramBundleInteractor):
    def transfer_artifacts(self, result, candidate):
        artifacts = {a.name: a for a in (*candidate.artifacts, *result.artifacts)}
        constraints = [{'step_id': p.step_id, 'preferences': [asdict(r) for r in p.payload.constraint_resolutions]}
                       for p in result.plans if p.payload.constraint_resolutions]
        return artifacts, constraints, PythonSdkPlan.summary(result.artifacts)
