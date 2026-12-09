"""Normal transfer compilation chooses by volume, layout and actual loaded tips."""
import pytest
from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.compilation_artifacts import validate_compilation_result
from processing_fixture import multichannel_inputs


def compile_plate(count, *, staged=False, volumes=None, windows=None, shift_target=False, cost=1, positions=None, clearances=None, loaded_positions=None):
    program, layout, execution, bindings = multichannel_inputs(count, volumes)
    if positions:
        execution['tips']['available_positions'] = positions
        for binding in bindings:
            binding['position'] = positions[int(binding['position'])-1]
    if shift_target:
        bindings[-1]['position'] = '96'
    policy = {'liquid_classes': {'Water': 'Water_96'}, 'volume_range_uL': [10, 300]}
    if staged:
        policy['prepared_tip_supports'] = {'tips': execution['tips']['available_positions']}
    if loaded_positions is not None:
        policy['prepared_tip_supports'] = {'tips': loaded_positions}
    execution['channel']['head96'] = {'tip_models': {'HTF_L': policy}, 'head_change_cost': cost}
    program['channel_batches']['independent_steps'] = windows if windows is not None else [
        [t['step_id'] for t in program['transfers']]]
    result, _, _ = build_program_bundle_preparer().compile(program, layout, execution, bindings, clearances=clearances)
    validate_compilation_result(result)
    return result


@pytest.mark.parametrize('count,staged,expected',[(8, False, False),(16, False, False),
    (16, True, True),(32, False, False),(32, True, True),(96, False, True)])
def test_head_selection_uses_native_methods(count, staged, expected):
    result = compile_plate(count, staged=staged)
    asp = [m for m in result.source_mapping if m.native_action == 'aspirate']
    assert len(asp) == count
    assert {m.function_name for m in asp} == ({'Head96Aspirate'} if expected else {'Channel_Aspirate_002'})
    assert len({m.hsl_line for m in asp}) == (1 if expected else count//8)
    if expected:
        assert {m.channel_index for m in asp} == set(range(1, count+1))
        from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
        method = next(a for a in result.artifacts if a.name == result.entrypoint)
        summary = HamiltonMultichannel().execution_summary(method.content.decode('ascii'))
        assert summary['aspiration_batches'] == [{'head': 'CO-RE 96', 'positions': count}]
        assert summary['tips_picked'] == count


@pytest.mark.parametrize('kwargs', [
    {'volumes':[50,100]*8}, {'shift_target':True},
    {'windows':[[f'step{i}' for i in range(8)], [f'step{i}' for i in range(8,16)]]},
])
def test_different_volumes_addresses_and_dependency_barriers_keep_channels(kwargs):
    result = compile_plate(16, staged=True, **kwargs)
    assert all(not m.function_name.startswith('Head96') for m in result.source_mapping)


@pytest.mark.parametrize('count',[16,32,96])
def test_local_decoder_transfers_every_well_once(count):
    from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor, HamiltonTransferSimulationInteractor
    from culsma_driver_hamilton.simulation.models import SimulationCompatibilityProfile, SimulationState
    result = compile_plate(count, staged=count<96)
    profile = SimulationCompatibilityProfile('head96',1,'10','300','0.1','300',('Water',),('2.5',),('5',),
        available_channels=tuple(range(1,9)), head96_liquid_classes={'Water_96':'Water'})
    method = HamiltonMethodDecodeInteractor().decode(result.artifacts,result.entrypoint,profile)
    state = SimulationState(vessels={}, aliases={}, available_tips=[f'tips/{i}' for i in range(1,count+1)], waste_positions=['Head96/default_waste'])
    for i in range(1,count+1):
        for plate, volume in [('source',80),('target',0)]:
            well = f'{plate}/{i}'
            state.vessels[well] = {'capacity_uL':'2000','volume_uL':str(volume)}
            state.aliases[well] = well
    for action in method.actions:
        HamiltonTransferSimulationInteractor().apply(action,state,profile)
    assert len(state.used_tips) == count
    assert not state.tip_attached
    for i in range(1,count+1):
        assert float(state.vessels[f'source/{i}']['volume_uL']) == 30
        assert float(state.vessels[f'target/{i}']['volume_uL']) == 50


def test_switch_cost_changes_the_choice_without_a_well_count_threshold():
    short = compile_plate(16, staged=True, cost=24)
    long = compile_plate(32, staged=True, cost=24)
    assert {m.function_name for m in short.source_mapping if m.native_action=='aspirate'} == {'Channel_Aspirate_002'}
    assert {m.function_name for m in long.source_mapping if m.native_action=='aspirate'} == {'Head96Aspirate'}


def test_raised_traverse_is_preserved_in_shared_move_block():
    result = compile_plate(16, staged=True, clearances={
        'step0': {'pipette_traverse': {'begin_min_tip_z_mm': 270, 'end_min_tip_z_mm': 270}}
    })
    source = next(a.content for a in result.artifacts if a.name == result.entrypoint)
    assert b'CulsmaPipetting::MountedTraverse(' in source
    assert b'CulsmaPipetting::Head96Aspirate(' not in source


def test_prepared_row_support_uses_the_sdk_row_pickup_record():
    slots = [str(1+8*column+row) for column in range(12) for row in (0,1)]
    result = compile_plate(24, staged=True, positions=slots)
    assert {m.function_name for m in result.source_mapping if m.native_action=='tip_pickup'} == {'Head96PickUpRows'}


def test_geometry_distinguishes_translations_from_wrapping_or_missing_nozzles():
    from culsma_driver_hamilton.instruments.pipetting.head_selection import translated_grid, pickup_strip
    assert translated_grid((0,1,8,9), (8,9,16,17))
    assert not translated_grid((6,7), (7,8))
    assert pickup_strip(range(16)) == 'columns'
    assert pickup_strip(range(0,96,8)) == 'rows'
    assert pickup_strip((0,1,3,7)) is None


@pytest.mark.parametrize('volumes', [[50]*95+[100], [50]*48+[100]*48, [50,100]*48])
def test_full_plate_with_mixed_volumes_preserves_every_well_request(volumes):
    from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor
    from culsma_driver_hamilton.simulation.models import SimulationCompatibilityProfile
    result = compile_plate(96, volumes=volumes)
    profile = SimulationCompatibilityProfile('mixed',1,'10','300','0.1','300',('Water',),('2.5',),('5',),
        available_channels=tuple(range(1,9)), head96_liquid_classes={'Water_96':'Water'})
    method = HamiltonMethodDecodeInteractor().decode(result.artifacts, result.entrypoint, profile)
    for kind, plate in [('aspirate', 'source'), ('dispense', 'target')]:
        moves = [action for action in method.actions if action.kind == kind]
        assert all(action.function.startswith('Channel_') for action in moves)
        assert len(moves) == len(volumes)
        assert {action.location: float(action.volume_uL) for action in moves} == {
            f'{plate}/{i+1}': volume for i, volume in enumerate(volumes)}


@pytest.mark.parametrize('phase,setting,value', [
    (1, 'liquidHeight', 3), (2, 'liquidHeight', 4), (1, 'capacitiveLLD', 1),
    (1, 'liquidClass', 'another'), (2, 'mixCycles', 2),
])
def test_one_lane_with_different_settings_cannot_share_the_head_stroke(phase, setting, value):
    from dataclasses import replace
    from culsma_driver_hamilton.instruments.pipetting.head_selection import HamiltonHeadSelection
    result = compile_plate(16, staged=True)
    fragments = list(result.fragments)
    actions = list(fragments[-1].actions)
    action = actions[phase]
    assert setting in {p.name for p in action.arguments}
    actions[phase] = replace(action, arguments=tuple(
        replace(p, value=value) if p.name == setting else p for p in action.arguments))
    fragments[-1] = replace(fragments[-1], actions=tuple(actions))
    assert not HamiltonHeadSelection().candidate(fragments, result.profile)


@pytest.mark.parametrize('count', [16, 96])
def test_cannot_publish_pickup_when_declared_support_is_one_tip_short(count):
    from culsma_driver_hamilton.models import MethodPreparationError
    with pytest.raises(MethodPreparationError, match=f'tips/{count} is absent') as error:
        compile_plate(count, loaded_positions=[str(i) for i in range(1, count)])
    assert error.value.code == 'HAM_TIP_LOAD_CONFLICT'


def test_tip_load_validation_checks_only_requested_positions_on_declared_supports():
    from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
    from culsma_driver_hamilton.models import MethodPreparationError
    inventory = HamiltonTipInventoryInteractor()
    supports = {'support': ['1', '3']}
    inventory.validate_planned_pickups([('rack', '2'), ('support', '3')], supports)
    with pytest.raises(MethodPreparationError, match='support/2'):
        inventory.validate_planned_pickups([('support', '2')], supports)
