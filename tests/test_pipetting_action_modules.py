"""Independent action modules cross shared preparation without feature branches."""
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
import json
from types import SimpleNamespace

from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.models import MethodArtifact
from culsma_driver_hamilton.instruments.pipetting.action_modules import (
    PipettingActionModules, StrokeAspirationContext,
)
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonModuleReport
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import Decision, StrokeSelection
from culsma_driver_hamilton.instruments.pipetting.mixing import HamiltonContinuousMixing
from test_tip_selection import mixed_inputs, mixed_device, transfer_intent
from test_continuous_mixing import compile_mix


class ExampleActionModule:
    """A different module: no mixing names or report filenames in consumers."""
    def __init__(self, decision=None):
        self.decision = decision
        self.contexts = []

    def select_aspiration(self, context):
        self.contexts.append(context)
        return self.decision

    def lower(self, fragments, profile):
        return tuple(replace(f, actions=tuple(replace(a,
            report_fields=(('purpose', 'example_action'), ('module_value', 17)))
            for a in f.actions)) for f in fragments), profile

    def finish(self, result):
        raw = json.dumps({'planned_steps': [p.step_id for p in result.plans]}).encode()
        artifact = MethodArtifact('example-action.json', 'application/json', raw, sha256(raw).hexdigest())
        return replace(result, artifacts=(*result.artifacts, artifact),
            reports=(*result.reports, HamiltonModuleReport('example_action', artifact)))


def test_module_dispatch_decline_and_decision_bind_without_mixing_branch():
    result = compile_mix()
    plan = result.plans[0]
    stroke = plan.payload.strokes[0]
    decision = Decision('fixed', Decimal(2), Decimal(0), False, Decimal(0), 'example')
    declining, selecting = ExampleActionModule(), ExampleActionModule(decision)
    modules = PipettingActionModules((declining, selecting))
    profiles = SimpleNamespace()  # No resolve/select: the module supplies the decision.
    intent = SimpleNamespace(step_id=plan.step_id, target=SimpleNamespace(container_id='sample'),
        aliquots=(SimpleNamespace(source=SimpleNamespace(container_id='sample')),))
    selector = StrokeSelection(profiles, {plan.step_id: {'sample': 205}}, action_modules=modules)
    bound = selector.bind(plan, intent, result.profile)
    assert bound.payload.strokes[0].aspiration == decision
    assert selector.volumes == {'sample': Decimal(205)}
    assert declining.contexts == selecting.contexts
    context, = selecting.contexts
    assert context == StrokeAspirationContext(plan, stroke, result.profile, profiles, Decimal(205), 'home')
    assert PipettingActionModules(()).select_aspiration(context) is None
    # Default composition registers the same action implementation for both shared stages.
    assert isinstance(PipettingActionModules.standard().modules[0], HamiltonContinuousMixing)
    assert HamiltonContinuousMixing().select_aspiration(context) is None  # grouped profile is not scalar


def test_module_reports_and_action_metadata_flow_through_bundle_and_batch(tmp_path):
    module = ExampleActionModule()
    modules = PipettingActionModules((module,))
    owner = build_program_bundle_preparer()
    owner.compiler.emitter.action_modules = modules
    args = mixed_inputs()
    result, _, _ = owner.compile(*args)
    artifact, = result.report_artifacts()
    assert result.report_values() == {'example_action': result.reports[0].value()}
    assert artifact.name == 'example-action.json'
    assert result.reports[0].value() == {'planned_steps': [p.step_id for p in result.plans]}
    contract = json.loads(next(a.content for a in result.artifacts if a.name == 'pipetting-monitoring.json'))
    assert all(a['purpose'] == 'example_action' and a['module_value'] == 17 for a in contract['actions'])
    prepared = owner.prepare(*args)
    assert prepared['report']['example_action'] == result.report_values()['example_action']

    device, _, bindings = mixed_device(tmp_path)
    device.preparer.compiler.emitter.action_modules = modules
    operations = (SimpleNamespace(intent=transfer_intent('ordinary', 5), bindings=bindings, description={}),)
    batch = device.prepare_batch('module-batch', operations)
    assert batch.report['example_action'] == {'planned_steps': ['ordinary']}
    assert 'continuous_mixing' not in batch.report
    assert any(a.name == 'example-action.json' for a in batch.artifacts)


def test_mixing_report_and_native_volume_are_supplied_by_the_module():
    result = compile_mix(7, 40)
    action = next(a for f in result.fragments for a in f.actions if a.source_members)
    assert action.native_volume_uL == 0 and action.stroke.volume_uL == 40
    assert replace(action, main_volume_uL=None).native_volume_uL == 40
    fields = dict(action.report_fields)
    assert fields['mix_cycles'] == 7 and fields['verification_status'] == 'completed'
    reports = {r.name: r for r in result.reports}
    assert set(reports) == {'continuous_mixing', 'pipetting_strategies'}
    assert result.report_values()['continuous_mixing']['groups'][0]['cycles'] == 7
    steps = result.report_values()['pipetting_strategies']['steps']
    assert steps[0]['aspiration'][0]['member_step_ids'] == [p.step_id for p in result.plans]
    assert not any(s['aspiration'] for s in steps[1:])
    assert result.report_artifacts() == tuple(r.artifact for r in reports.values())
    # No modules means shared stages preserve input and contribute no reports.
    empty = PipettingActionModules(())
    assert empty.lower(result.fragments, result.profile) == (result.fragments, result.profile)
    assert empty.finish(result) is result


def test_bundle_and_direct_compiler_use_one_registered_collection_for_both_stages():
    from test_continuous_mixing import inputs
    args = inputs(2, 40)
    decision = Decision('fixed', Decimal('2.5'), Decimal(0), False, Decimal(0), 'module-test')
    module = ExampleActionModule(decision)
    modules = PipettingActionModules((module,))
    owner = build_program_bundle_preparer()
    owner.compiler.emitter.action_modules = modules
    # The caller provides geometry/material state, not a second implicit module registry.
    profiles = SimpleNamespace()
    identity = args[0]['transfers'][0]['target']['container_id']
    selection = StrokeSelection(profiles, {'mix0': {identity: 205}})
    selection.volumes['previous-compilation'] = Decimal(99)
    bound = selection.for_modules(modules)
    assert bound.action_modules is modules and bound.volumes == {}
    assert bound.profiles is profiles and bound.snapshots == selection.snapshots
    original_compile = owner.compiler.compile
    captured = {}

    def capture(*args, **kwargs):
        captured.update(args=args, kwargs=kwargs)
        return original_compile(*args, **kwargs)

    owner.compiler.compile = capture
    result, _, _ = owner.compile(*args, aspiration=selection)
    assert len(module.contexts) == 2  # Previously zero, despite lower()/finish() being called.
    assert all(p.payload.strokes[0].aspiration == decision for p in result.plans)
    assert result.report_values() == {'example_action': {'planned_steps': ['mix0', 'mix1']}}
    assert selection.action_modules is None
    assert selection.volumes == {'previous-compilation': Decimal(99)}
    owner.compile(*args, aspiration=selection)
    assert [c.before for c in module.contexts] == [Decimal(205)] * 4
    direct = original_compile(*captured['args'], **captured['kwargs'])
    assert len(module.contexts) == 6
    assert [c.before for c in module.contexts] == [Decimal(205)] * 6
    assert direct.report_values() == result.report_values()
    assert selection.volumes == {'previous-compilation': Decimal(99)}
