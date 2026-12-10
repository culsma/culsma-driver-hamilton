from copy import deepcopy
from types import SimpleNamespace
import pytest
from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
from culsma_driver_hamilton.instruments.pipetting.tips.state import HamiltonTipState


def configuration(selected=None):
    tips = {'labware': 'small', 'available_positions': [f'small/{i}' for i in range(3, 97)] + ['large/1','large/2']}
    if selected is not None:
        tips['selection_positions'] = selected
    return {'device_id':'test', 'execution':{'tips':tips, 'tip_methods':{}}}


def test_original_short_candidate_pool_keeps_legacy_history():
    state = HamiltonTipState(configuration([f'small/{i}' for i in range(61,67)]))
    state.restore_consumable_positions({'small':56}, [])
    assert state.remaining_tip_positions() == [f'small/{i}' for i in range(61,67)]
    assert len(state.configuration['execution']['tips']['available_positions']) == 96


def test_noncontiguous_pickup_restart_and_changed_candidates_never_reuse_tip():
    state = HamiltonTipState(configuration(['small/65','large/2']))
    row = dict(step_id='s',action_id='s:stroke:0',rack='small',position='65',pickup=True)
    prepared = SimpleNamespace(report={'tip_selections':[row]})
    assert state.record_tip_consumption(prepared,'completed',1,{}) == {'small':1}
    assert state.remaining_tip_positions() == ['large/2']
    history = [{'consumption':{'small':56},'positions':{}},
               {'consumption':{'small':1},'positions':{'small':['65']}}]
    restored = HamiltonTipState(configuration(['small/59','small/65','small/66','large/2']))
    restored.restore_consumable_positions({'small':57}, history)
    assert restored.remaining_tip_positions() == ['small/59','small/66','large/2']
    assert restored.tip_consumption == {'small':57}


def test_reserved_positions_remain_unavailable_without_claiming_pickups():
    state = HamiltonTipState(configuration())
    state.restore_consumable_positions({'small':58,'large':1}, [
        {'consumption':{'small':56},'positions':{}},
        {'consumption':{'small':1},'positions':{'small':['59']}},
        {'consumption':{'small':1,'large':1},'positions':{'small':['60'],'large':['1']}}])
    assert state.remaining_tip_positions()[0] == 'small/61'
    assert 'large/1' not in state.remaining_tip_positions()
    assert state.last_pickup_positions == {}


def test_current_load_excludes_previous_load_positions():
    inventory = HamiltonTipInventoryInteractor()
    legacy, blocked = inventory.position_history({'small':1}, [
        {'consumption':{'small':1},'positions':{'small':['65']}},
        {'consumption':{'small':1},'positions':{'small':['66']}}])
    assert legacy == {'small':0} and blocked == {'small/66'}


def test_selection_validates_identity_without_mutating_stock():
    inventory = HamiltonTipInventoryInteractor()
    tips = configuration(['small/65'])['execution']['tips']; original=deepcopy(tips)
    assert inventory.selected(tips,['small/64','small/65']) == ['small/65']
    assert tips == original
    tips['selection_positions']=['absent/1']
    with pytest.raises(ValueError,match='installed tip pool'):
        inventory.selected(tips, tips['available_positions'])


def test_pickup_positions_excludes_held_tip_reuse():
    rows = [dict(rack='small',position='65',pickup=True),
            dict(rack='small',position='65',pickup=False),
            dict(rack='large',position='2',pickup=True)]
    assert HamiltonTipInventoryInteractor().pickup_positions(rows) == {'small':['65'],'large':['2']}


def test_compilation_selects_candidates_without_mutating_installed_stock():
    from test_tip_selection import mixed_inputs
    from culsma_driver_hamilton.assembly import build_program_bundle_preparer
    program, layout, execution, bindings = mixed_inputs()
    execution['tips']['selection_positions'] = ['small_stock/8','large_stock/9']
    program['transfers'][0]['aliquots'][0]['volume_uL'] = 150
    before = deepcopy(execution)
    owner = build_program_bundle_preparer()
    result, _, _ = owner.compile(program, layout, execution, bindings)
    assert owner.tip_selection_report(result)['resource_positions'] == {'large_stock':['9']}
    assert execution == before


def test_preparation_settings_resolve_filters_once_and_keep_history_independent():
    original = configuration(['small/65', 'large/2'])
    inventory = HamiltonTipInventoryInteractor()
    resolved = inventory.preparation_settings(original['execution'])
    assert resolved['tips']['available_positions'] == ['small/65', 'large/2']
    assert 'selection_positions' not in resolved['tips']
    assert inventory.preparation_settings(resolved) == resolved
    state = HamiltonTipState(original)
    state.restore_consumable_positions({'small': 1}, [
        {'consumption': {'small': 1}, 'positions': {'small': ['65']}}])
    prepared = state.preparation_settings()
    assert prepared['tips']['available_positions'] == ['large/2']
    assert 'selection_positions' not in prepared['tips']
    assert inventory.preparation_settings(prepared) == prepared
    prepared['tips']['available_positions'].clear()
    assert state.remaining_tip_positions() == ['large/2']
    assert state.configuration == original


def test_preparation_settings_reject_unknown_selection_without_changing_input():
    settings = configuration(['absent/1'])['execution']
    before = deepcopy(settings)
    with pytest.raises(ValueError, match='installed tip pool'):
        HamiltonTipInventoryInteractor().preparation_settings(settings)
    assert settings == before
