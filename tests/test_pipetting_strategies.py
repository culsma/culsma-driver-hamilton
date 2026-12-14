"""One station policy for preview, known and live source planning, and compiled travel."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.traverse import MountedTravel
from culsma_driver_hamilton.simulation.aspiration import verify_aspiration
from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor
from culsma_driver_hamilton.simulation.models import SimulationCompatibilityProfile
from test_emptying import inputs, preview, compile_transfer, LIQUID, CHANNEL, FIXED
from test_tip_selection import mixed_inputs


@pytest.mark.parametrize('before,selected,mode', [
    (130,'hamilton','aspirate_all'), (155,'culsma','fixed'), (300,'hamilton','capacitive')])
@pytest.mark.parametrize('live', [False, True])
def test_one_decision_reaches_preflight_hsl_and_simulation(before, selected, mode, live):
    data = inputs(before)
    check = preview(data)
    assert check['aspiration_strategy'] == dict(selection=selected,mode=mode)
    if live:
        from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection
        selection = StrokeSelection(data[-1], {'transfer_1':{'resolved_source':None}})
        result, _, _ = build_program_bundle_preparer().compile(*data[:4], aspiration=selection)
    else:
        result = compile_transfer(data)
    report = result.report_values()['pipetting_strategies']
    assert 'preferences' not in report
    row, = report['steps']
    if live:
        assert row['aspiration'][0]['selection'] == 'after_detection'
        assert mode in row['aspiration'][0]['candidate_modes']
    else:
        assert row['aspiration'] == [dict(stroke_id='transfer_1:stroke:0', mode=mode, selection=selected)]
    assert row['travel'] == 'hamilton'
    profile = SimulationCompatibilityProfile('test', 1, '10', '300', '0.1', '300', (LIQUID,), ('2.5',), ('5',),
        aspiration_methods=tuple(data[-1].simulation_rules(['source'], ['tips'])))
    decoded = HamiltonMethodDecodeInteractor().decode(result.artifacts, result.entrypoint, profile)
    draw, = [a for a in decoded.actions if a.kind == 'aspirate']
    assert Decimal(draw.volume_uL) == 130
    if live:
        assert 'livePolicy' in dict(draw.parameters)
    else:
        params = dict(draw.parameters)
        assert int(params['liquidFollowing']) == int(params['capacitiveLLD']) == int(selected == 'hamilton')
        assert int(params['aspirateMode']) == (2 if mode == 'aspirate_all' else 0)
    verify_aspiration(draw, SimpleNamespace(plate_locations={},tip_identity='tips/1'),
                      profile, Decimal(before), Decimal(draw.volume_uL))


def test_live_bands_include_independent_emptying_and_following_flags():
    data = inputs(155)
    assert preview(inputs(130, [FIXED]))['aspiration_strategy'] == dict(selection='culsma',mode='aspirate_all')
    profiles = data[-1]
    location = ('source','E2','tips',CHANNEL,LIQUID,'home')
    detected = profiles.select(*location, None, 130)
    for amount in (130, 155, 210, 300, 450):
        band, = [b for b in detected.bands if b.contains(Decimal(amount))]
        assert band.decision == profiles.select(*location, amount, 130)
    assert not any(b.contains(Decimal(100)) for b in detected.bands)


def test_route_follows_clearance_without_a_provider_setting():
    program, layout, execution, bindings = mixed_inputs()
    owner = build_program_bundle_preparer()
    owner.mounted_travel = MountedTravel(182.7,205.7,25,42.5,10)
    for mounted in (False,True):
        result, _, _ = owner.compile(program, layout, execution, bindings,
            mounted_steps={'transfer_1'} if mounted else set())
        plan, = result.report_values()['pipetting_strategies']['steps']
        assert plan['travel'] == ('culsma' if mounted else 'hamilton')
        source = next(a.content for a in result.artifacts if a.name == result.entrypoint)
        assert (b'CulsmaPipetting::MountedTraverse(' in source) == mounted
        assert (b'CulsmaPipetting::MountedRetract(' in source) == mounted
        if mounted:
            assert plan['required_travel']['begin_min_tip_z_mm'] == 260.2
            assert b'260.2' in source


def test_mix_preview_uses_same_action_decision_as_both_renderers():
    from copy import deepcopy
    from dataclasses import replace
    from test_tip_selection import transfer_intent
    from culsma_driver_hamilton.venus.python_sdk import build_sdk_bundle
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection

    program, layout, execution, bindings, profiles = inputs(300)
    item, = program['transfers']
    item.update(target=deepcopy(item['aliquots'][0]['source']), self_transfer_policy='pipette_mix')
    program['transfers'] = [dict(deepcopy(item), step_id=f'transfer_{i}') for i in range(1, 4)]
    snapshot = program['material_snapshots'][0]
    program['material_snapshots'] = [deepcopy(snapshot) for _ in range(4)]
    intent = transfer_intent('transfer_1', 130)
    ref = intent.aliquots[0].source
    intent = replace(intent, target=ref, selection_kind='pipette_mix')
    check, = profiles.assess_transfer(intent, [SimpleNamespace(reference=ref, labware='source', well='E2')],
                                     [SimpleNamespace(reference=ref, volume_uL=300)])
    assert check['aspiration_strategy'] == dict(selection='culsma', mode='fixed')
    for build in (build_program_bundle_preparer, build_sdk_bundle):
        selector = StrokeSelection(profiles, {t['step_id']: snapshot for t in program['transfers']})
        result, _, _ = build().compile(program, layout, execution, bindings, aspiration=selector)
        steps = result.report_values()['pipetting_strategies']['steps']
        draw, = [a for s in steps for a in s['aspiration']]
        assert {k: draw[k] for k in ('selection','mode')} == check['aspiration_strategy']
        assert draw['member_step_ids'] == [t['step_id'] for t in program['transfers']]
