"""Translate resolved channel commands using public hamilton_venus methods only."""
from decimal import Decimal
from math import isfinite
from dataclasses import fields

from ...instruments.pipetting.aspiration.detected import DetectedSourceDecision, VolumeBand
from ...instruments.pipetting.aspiration.selection import Decision
from ...instruments.pipetting.aspiration.geometry import Geometry
from .plan import PythonSdkPlan, unsupported
from ...instruments.pipetting.strategy_report import StrategyReport


class LevelPolicy:
    """Rehydrate the original decision table. No independent height policy in the SDK binding."""
    def __init__(self, data):
        g = data['geometry']
        def points(name):
            return tuple(tuple(Decimal(x) for x in row) for row in g[name])
        geometry = Geometry(points('segments'), points('wall'), points('tip'),
                            Decimal(g['native_floor']), Decimal(g['inlet']))
        def decision(values):
            typed = dict(values)
            for field in fields(Decision):
                if field.name.endswith(('_mm', '_uL')) and typed.get(field.name) is not None:
                    typed[field.name] = Decimal(typed[field.name])
            return Decision(**typed)
        bands = tuple(VolumeBand(Decimal(b['lower']), Decimal(b['upper']), b['include_lower'],
                                 b['include_upper'], decision(b['decision'])) for b in data['bands'])
        self.policy = DetectedSourceDecision(geometry, bands, data['evidence'])

    def resolve(self, response, channel):
        rows = response.return_parameters['channels']
        rows = [r for r in rows if r['channel'] == channel]
        if len(rows) != 1:
            raise ValueError('Missing or ambiguous SDK detection channel')
        height = rows[0]['liquidLevel_mm']
        if type(height) not in (int, float) or not isfinite(height):
            raise ValueError('Invalid SDK detection height')
        decision = self.policy.select_height(height)
        if decision is None:
            raise ValueError('No aspiration decision at returned height')
        estimate = self.policy.geometry.volume_at(Decimal(str(height)))
        return height, float(estimate), {k: v[0] for k, v in decision.arguments().items()}, StrategyReport.aspiration(decision)


class ChannelCommand:
    """Bind all static arguments before the first command in the batch."""
    def __init__(self, command):
        self.command = command
        self.kind = command['kind']
        self.channel = command['channel']
        self.position = dict(channels=[self.channel], positions=[command['position']])
        self.policy = LevelPolicy(command['detection']) if 'detection' in command else None
        self.options = self.arguments({})
        if self.policy:
            for band in self.policy.policy.bands:
                self.arguments({k: v[0] for k, v in band.decision.arguments().items()})

    def arguments(self, overrides):
        from hamilton_venus.models import AspirateSettings, DispenseSettings
        from hamilton_venus.models.enums import EjectMode
        if self.kind == 'tip_pickup':
            return self.position
        if self.kind == 'tip_eject':
            return dict(**self.position, eject_mode=EjectMode.POSITIONS)
        if self.kind not in ('aspirate', 'dispense'):
            unsupported(f'Unknown channel action {self.kind}')
        q = {**self.command['settings'], **overrides}
        shared = dict(capacitive_lld=q.pop('capacitiveLLD'), liquid_following=q.pop('liquidFollowing'),
                      submerge_depth=q.pop('submergeDepth'), fixed_height=q.pop('liquidHeight'),
                      mix_cycles=q.pop('mixCycles'), mix_position=q.pop('mixPosition'),
                      mix_volume=q.pop('mixVolume'), touch_off=q.pop('touchOff'),
                      air_transport_retract_dist=q.pop('airTransportRetractDist'))
        options = dict(**self.position, volumes=self.command['volume_uL'])
        if self.kind == 'aspirate':
            options.update(liquid_class=self.command['liquid_class'], settings=AspirateSettings(
                **shared, aspirate_mode=q.pop('aspirateMode'), pressure_lld=q.pop('pressureLLD'),
                max_lld_difference=q.pop('maxLLdDifference'), touch_off_height=q.pop('aspPosAboveTouch')))
        else:
            options.update(settings=DispenseSettings(
                **shared, dispense_mode=q.pop('dispenseMode'), use_side_touch=q.pop('sideTouch'),
                touch_off_height=q.pop('dispPositionAboveTouch')))
        if q:
            unsupported(f'Unmapped channel settings {sorted(q)}')
        return options


class PipettingReceipt:
    def observe(self, action, method, options, receipts):
        rows = []
        for command in self.commands:
            row = {key: command[key] for key in ('channel', 'step_id', 'stroke_id', 'position',
                   'aliquot_index', 'span', 'members', 'per_cycle_completion_observed', 'fresh_tip',
                   'head') if key in command}
            row.update(action=action, status='unknown')
            rows.append(row)
        receipts.extend(rows)
        response = method(**options)
        for row in rows:
            row.update(return_status=response.return_status, return_code=response.return_code,
                       command_id=response.id)
        if not response.success:
            raise ValueError(f'SDK did not confirm {action}')
        for row in rows:
            row.update(status='returned', main_error=response.return_code)
        return response


class ChannelPhaseCommand(PipettingReceipt):
    """One simultaneous phase, retaining a distinct identity and response record per lane."""
    evidence_key = 'pipetting'
    operation_kinds = ('transfer',)
    instrument_drivers = {'pipetting': ('transfer',)}
    kinds = ('tip_pickup', 'tip_eject', 'aspirate', 'dispense')

    @staticmethod
    def project_block(block, context):
        if not context.compilation:
            unsupported('Missing resolved SDK transfer plan')
        compiled = PythonSdkPlan.read(context.compilation.artifacts)
        steps = [op.intent.step_id for op, _ in block]
        selected = set(steps)
        if [step for step in compiled['steps'] if step in selected] != steps:
            unsupported('Transfer identities or order changed during compilation')
        return [phase for phase in compiled['phases'] if PythonSdkPlan.members(phase) & selected]

    def __init__(self, phase):
        self.commands = phase
        self.lanes = [ChannelCommand(c) for c in phase]
        self.kind = self.lanes[0].kind
        self.channels = [lane.channel for lane in self.lanes]
        if (len(set(self.channels)) != len(phase) or any(l.kind != self.kind for l in self.lanes)
                or len({bool(l.policy) for l in self.lanes}) != 1):
            unsupported('Inconsistent simultaneous channel command')
        self.positions = dict(channels=self.channels, positions=[c['position'] for c in phase])
        self.options = self.combine([lane.options for lane in self.lanes])

    def combine(self, options):
        if len(options) == 1:
            return options[0]
        values = {**options[0], **self.positions}
        if 'volumes' in values:
            values['volumes'] = [item['volumes'] for item in options]
            if 'liquid_class' in values:
                values['liquid_class'] = [item['liquid_class'] for item in options]
            model = values['settings']
            fields = {}
            for key, first in model.model_dump().items():
                items = [getattr(item['settings'], key) for item in options]
                fields[key] = first if all(x == first for x in items) else items
            values['settings'] = type(model)(**fields)
        return values

    @property
    def required_methods(self):
        return (self.kind, 'detect_liquid_level') if self.lanes[0].policy else (self.kind,)

    @property
    def planned_pickups(self):
        return len(self.lanes) if self.kind == 'tip_pickup' else 0

    def send(self, client, receipts):
        options = self.options
        if self.lanes[0].policy:
            response = self.observe('detect_liquid_level', client.detect_liquid_level, self.positions, receipts)
            resolved = []
            for lane, row in zip(self.lanes, receipts[-len(self.lanes):], strict=True):
                height, estimate, selected, strategy = lane.policy.resolve(response, lane.channel)
                row.update(liquid_level_mm=height, estimated_volume_uL=estimate,
                           physical_measurement=False, selected=selected, aspiration_strategy=strategy)
                resolved.append(lane.arguments(selected))
            options = self.combine(resolved)
        self.observe(self.kind, getattr(client, self.kind), options, receipts)
        return self.planned_pickups
