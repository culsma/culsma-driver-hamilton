"""Direct contracts for the regrouped business methods and instance boundaries."""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.tips.lifecycle import TipLifecycle
from culsma_driver_hamilton.repositories.handoff_profiles import (
    HandoffProfileRepository, HandoffGeometry, MAX_BYTES, SCHEMA, TRAVERSE_SCHEMA,
)
from test_tip_selection import mixed_inputs, transfer_intent


@pytest.fixture
def profile_bundle(tmp_path):
    # Synthetic geometry verifies storage semantics, not an installed instrument.
    reference = dict(id='synthetic-support', revision=1, sha256='a'*64)
    record = dict(schema=SCHEMA, models=[dict(model_id='plate', support_profile=reference,
                                            offset_mm=[1, 2, 3])])
    path = tmp_path/'source.json'
    path.write_text(json.dumps(record))
    return path, reference, record


def test_handoff_repository_parses_and_loads_exact_model(profile_bundle, tmp_path):
    path, ref, _ = profile_bundle
    repository = HandoffProfileRepository(tmp_path/'store')
    raw = repository.read_bytes(path)
    model = repository.parse_bundle(raw)['plate']
    assert isinstance(model, HandoffGeometry)
    assert model.support == repository.profile_reference(ref)
    assert model.endpoint((10,20,30)) == (11,22,33)
    selection, = repository.install_bundle(path)
    assert repository.bundle_selection(selection) == (selection['bundle_sha256'],'plate')
    assert repository.load_model(selection) == model
    assert repository.load_geometry(selection, model.support) == model
    with pytest.raises(ValueError,match='support profile'):
        repository.load_geometry(selection,replace(model.support,revision=2))


def test_handoff_instances_do_not_share_store_or_accept_changed_bytes(profile_bundle, tmp_path):
    path,_,_ = profile_bundle
    first,second = HandoffProfileRepository(tmp_path/'first'),HandoffProfileRepository(tmp_path/'second')
    selection, = first.install_bundle(path)
    with pytest.raises(ValueError,match='unavailable'):
        second.load_model(selection)
    assert not second.store.exists()
    (first.store/(selection['bundle_sha256']+'.json')).write_bytes(b'changed')
    with pytest.raises(ValueError,match='content changed'):
        first.load_model(selection)


def test_handoff_invalid_install_leaves_store_uncreated(profile_bundle,tmp_path):
    path,_,record = profile_bundle
    record['models'].append(deepcopy(record['models'][0]))
    path.write_text(json.dumps(record))
    repository = HandoffProfileRepository(tmp_path/'store')
    with pytest.raises(ValueError,match='unique model'):
        repository.install_bundle(path)
    assert not repository.store.exists()
    path.write_bytes(b'x'*(MAX_BYTES+2))
    raw = repository.read_bytes(path)
    assert len(raw) == MAX_BYTES+1
    with pytest.raises(ValueError,match='exceeds'):
        repository.parse_bundle(raw)


def test_handoff_traverse_requires_the_matching_geometry(profile_bundle,tmp_path):
    path,ref,_ = profile_bundle
    repository = HandoffProfileRepository(tmp_path/'store')
    geometry, = repository.install_bundle(path)
    record = dict(schema=TRAVERSE_SCHEMA,models=[dict(model_id='travel',handoff_profile=geometry,
        clearance_profile=ref,tip_profile=ref,pipette_traverse=dict(begin_min_tip_z_mm=20,end_min_tip_z_mm=25))])
    path.write_text(json.dumps(record))
    selection, = repository.install_bundle(path)
    assert repository.load_traverse(selection,geometry).heights.end_min_tip_z_mm == 25
    with pytest.raises(ValueError,match='installed handoff geometry'):
        repository.load_traverse(selection,{**geometry,'model_id':'another-plate'})


def test_default_handoff_store_is_resolved_for_each_instance(monkeypatch,tmp_path):
    monkeypatch.setenv('CULSMA_HAMILTON_PROFILE_STORE',str(tmp_path/'first'))
    first = HandoffProfileRepository()
    assert first.default_store() == tmp_path/'first'
    monkeypatch.setenv('CULSMA_HAMILTON_PROFILE_STORE',str(tmp_path/'second'))
    second = HandoffProfileRepository()
    assert first.store == tmp_path/'first' and second.store == tmp_path/'second'


def test_lifecycle_reuse_stops_at_a_different_route():
    rules = TipLifecycle()
    intents = tuple(replace(transfer_intent(f'mix-{i}',150,mix=True),
                            self_transfer_policy='pipette_mix') for i in range(3))
    order = tuple(i.step_id for i in intents)
    assert rules.find_mix_continuations(intents,order,300,{}) == {'mix-1','mix-2'}
    assert rules.find_mix_continuations(intents,order,300,{'mix-1':'other-route'}) == set()
    assert rules.find_mix_continuations(intents,order,50,{}) == set()


def test_lifecycle_validation_is_repeatable_and_failure_keeps_plan_unchanged():
    program,layout,execution,bindings = mixed_inputs()
    compiled,_,_ = build_program_bundle_preparer().compile(program,layout,execution,bindings)
    rules = TipLifecycle()
    original = deepcopy(compiled.plans)
    rules.validate_plan(compiled.plans,compiled.profile)
    for plan in compiled.plans:
        assert rules.resource_effects(plan.payload.planning_context,plan.payload.strokes) == plan.resource_effects
    plan = compiled.plans[0]
    stroke = replace(plan.payload.strokes[0],pickup=False)
    bad = replace(plan,payload=replace(plan.payload,strokes=(stroke,)))
    with pytest.raises(ValueError):
        rules.validate_plan((bad,),compiled.profile)
    rules.validate_plan(compiled.plans,compiled.profile)
    assert compiled.plans == original


def test_profile_cli_uses_same_repository_contract(profile_bundle,tmp_path,monkeypatch,capsys):
    from culsma_driver_hamilton.profile_bundle_cli import main
    path,_,_ = profile_bundle
    monkeypatch.setenv('CULSMA_HAMILTON_PROFILE_STORE',str(tmp_path/'store'))
    main(['inspect',str(path)])
    assert json.loads(capsys.readouterr().out) == ['plate']
    main(['install',str(path)])
    selection, = json.loads(capsys.readouterr().out)
    assert HandoffProfileRepository().load_model(selection).model_id == 'plate'
