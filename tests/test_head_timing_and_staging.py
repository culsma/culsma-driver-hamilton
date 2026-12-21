"""Exercise the normal compiler, actual SDK calls, and their decoded liquid effects."""
from dataclasses import replace
import json
import pytest
from processing_fixture import multichannel_inputs
from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.compilation_artifacts import validate_compilation_result
from culsma_driver_hamilton.instruments.pipetting.timing import PipettingTiming, repeated_cycle_break_even, schedule_cost
from culsma_driver_hamilton.instruments.pipetting.head_selection import HamiltonHeadSelection
from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor, HamiltonTransferSimulationInteractor
from culsma_driver_hamilton.simulation.models import SimulationCompatibilityProfile, SimulationState, SimulationError


def timing_settings(channel_liquid=10, head_liquid=1):
    return {'profile_id': 'synthetic-test-not-hardware', 'head_change_seconds': 2,
            'call_seconds': {
                'channels': {'tip_pickup': 1, 'tip_return': 1, 'aspirate': channel_liquid,
                             'dispense': channel_liquid, 'tip_eject': 1},
                'head96': {'tip_pickup': 2, 'aspirate': head_liquid, 'dispense': head_liquid, 'tip_eject': 2}}}


def staging_input(count=16, *, slots=None, timing=None, occupancy=()):
    program, layout, execution, bindings = multichannel_inputs(count)
    layout['labware']['support'] = {'model': 'HTF_L', 'carrier': 'tip_carrier', 'site': '2'}
    if slots:
        for b in bindings:
            b['position'] = str(slots[int(b['position'])-1])
    policy = {'liquid_classes': {'Water': 'Water_96'}, 'volume_range_uL': [10,300],
              'prepared_tip_supports': {'support': list(occupancy)}, 'staging_supports': ['support']}
    execution['channel']['head96'] = {'tip_models': {'HTF_L': policy}, 'timing': timing or timing_settings()}
    program['channel_batches']['independent_steps'] = [[t['step_id'] for t in program['transfers']]]
    return program, layout, execution, bindings


def compile_staged(**kwargs):
    inputs = staging_input(**kwargs)
    result, _, _ = build_program_bundle_preparer().compile(*inputs)
    validate_compilation_result(result)
    return result


def simulate_compilation(result, source_slots, *, extra_tip=None):
    method = HamiltonMethodDecodeInteractor().decode(result.artifacts, result.entrypoint,
        SimulationCompatibilityProfile('test',1,'10','300','0.1','300',('Water',),('2.5',),('5',),
            available_channels=tuple(range(1,9)), head96_liquid_classes={'Water_96':'Water'}))
    profile = SimulationCompatibilityProfile('test',1,'10','300','0.1','300',('Water',),('2.5',),('5',),
        available_channels=tuple(range(1,9)), head96_liquid_classes={'Water_96':'Water'})
    count = len(source_slots)
    state = SimulationState(vessels={}, aliases={}, available_tips=[f'tips/{i}' for i in range(1,count+1)],
                            waste_positions=['Head96/default_waste'])
    if extra_tip:
        state.available_tips.append(extra_tip)
    for i in source_slots:
        for name, volume in [('source',80), ('target',0)]:
            address = f'{name}/{i}'
            state.aliases[address] = address
            state.vessels[address] = {'capacity_uL':'2000','volume_uL':str(volume)}
    for a in method.actions:
        HamiltonTransferSimulationInteractor().apply(a,state,profile)
    return state, method


@pytest.mark.parametrize('count,slots', [(16,None),(9,[1,3,7,9,25,48,59,80,96]), (1,[96])])
def test_tip_staging_is_generated_before_head_pickup_and_moves_liquid_once(count, slots):
    # Make the sparse head plan preferable without pretending these are measured seconds.
    result = compile_staged(count=count, slots=slots, timing=timing_settings(channel_liquid=100))
    assert result.preparation_fragments
    mapping = sorted(result.source_mapping,key=lambda m:m.hsl_line)
    assert mapping[0].purpose == 'tip_staging'
    assert len({m.tip_index for m in mapping if m.native_action=='tip_pickup'}) == count
    assert {m.function_name for m in mapping if m.native_action=='aspirate'} == {'Head96Aspirate'}
    state, method = simulate_compilation(result, slots or range(1,count+1))
    assert not state.tip_attached and not state.available_tips
    assert len(state.used_tips) == count
    for i in slots or range(1,count+1):
        assert float(state.vessels[f'source/{i}']['volume_uL']) == 30
        assert float(state.vessels[f'target/{i}']['volume_uL']) == 50
    returned = [a for a in method.actions if dict(a.parameters).get('return_to_support')]
    assert len(returned) == count
    # Staging and disposal both eject tips. Only the waste destination counts.
    ejections = [a for a in method.actions if a.kind == 'tip_eject']
    assert len(ejections) == 2 * count
    assert sum(a.location in state.waste_positions for a in ejections) == count
    report = json.loads(next(a.content for a in result.artifacts if a.name=='head-selection.json'))
    assert report['choices'][0]['estimated_seconds'] is not None
    assert report['choices'][0]['basis'] == 'configured_full_call_estimates'


def test_estimated_time_can_choose_either_head_for_identical_stock():
    fast8 = compile_staged(timing=timing_settings(channel_liquid=.01,head_liquid=100))
    fast96 = compile_staged(timing=timing_settings(channel_liquid=100,head_liquid=.01))
    assert not fast8.preparation_fragments
    assert fast96.preparation_fragments
    assert not any(m.function_name.startswith('Head96') for m in fast8.source_mapping)


def test_occupied_or_unknown_support_keeps_the_legal_channel_route():
    result = compile_staged(occupancy=('96',))
    assert not result.preparation_fragments
    inputs = staging_input()
    del inputs[2]['channel']['head96']['tip_models']['HTF_L']['prepared_tip_supports']['support']
    result, _, _ = build_program_bundle_preparer().compile(*inputs)
    assert not result.preparation_fragments


def test_partial_timing_falls_back_in_one_unit_without_blocking_execution():
    table = timing_settings()
    del table['call_seconds']['channels']['tip_return']
    result = compile_staged(timing=table)
    choices = HamiltonHeadSelection().choose(result.fragments,result.profile)
    assert all(c.estimated_seconds is None and c.timing_profile is None for c in choices)


def test_unexpected_tip_on_full_descent_is_detected_by_the_local_model():
    result = compile_staged(count=1,slots=[96],timing=timing_settings(channel_liquid=100))
    with pytest.raises(SimulationError,match='HAM_LOCAL_TIP_PATTERN_MISMATCH'):
        simulate_compilation(result,[96],extra_tip='support/1')


def test_setup_and_repeat_formula_is_not_a_fixed_well_count_threshold():
    assert repeated_cycle_break_even(10,34,16,8) == 4
    assert repeated_cycle_break_even(10,10,8,8) is None
    assert repeated_cycle_break_even(10,5,8,8) == 1
    assert repeated_cycle_break_even(10,5,8,20) is None
    assert repeated_cycle_break_even(10,0,8,9) == 1


@pytest.mark.parametrize('value', [-1, float('inf'), True])
def test_invalid_timing_has_a_configuration_error(value):
    from culsma_driver_hamilton.models import MethodPreparationError
    table = timing_settings(); table['head_change_seconds'] = value
    with pytest.raises(MethodPreparationError) as error:
        PipettingTiming.from_settings(table)
    assert error.value.code == "HAM_TIMING_INVALID"



def test_multiple_dependency_windows_reuse_empty_support_but_not_consumed_tips():
    program, layout, execution, bindings = staging_input(count=16,timing=timing_settings(channel_liquid=100))
    program['channel_batches']['independent_steps'] = [[f'step{i}' for i in range(8)], [f'step{i}' for i in range(8,16)]]
    result, _, _ = build_program_bundle_preparer().compile(program,layout,execution,bindings)
    choices = HamiltonHeadSelection().choose(result.fragments,result.profile)
    assert len(choices) == 2 and all(any(p.purpose == 'tip_staging' for p in c.phases) for c in choices)
    _, switches, _ = schedule_cost(tuple(p for c in choices for p in c.phases),False,result.profile.head96.timing,1)
    assert switches == 3  # channels -> 96 -> channels (new tips) -> 96
    state, _ = simulate_compilation(result,range(1,17))
    assert not state.tip_attached and not state.available_tips
    assert result.final_planning_context.next_tip_index == 16


def test_staging_groups_only_compatible_source_and_destination_geometry():
    from culsma_driver_hamilton.instruments.pipetting.tip_staging import HamiltonTipStaging
    aligned = compile_staged(count=16,timing=timing_settings(channel_liquid=100))
    choices = HamiltonHeadSelection().choose(aligned.fragments,aligned.profile)
    prep = [p for p in choices[0].phases if p.purpose=='tip_staging']
    assert len(prep)==4 and all(len(p.members)==8 for p in prep)
    # Exactly two groups of eight tips; explicit (empty) rack does not mutate.
    assert aligned.profile.head96.supports['support'] == []
    from culsma_driver_hamilton.instruments.pipetting.models import HamiltonLiquidPosition
    original = aligned.fragments[0]
    moved = HamiltonTipStaging().move_tip_to_support(original,HamiltonLiquidPosition('support','90'),3)
    assert len(moved.actions)==2 and all(a.channel_index==3 and a.stroke.volume_uL==0 for a in moved.actions)
    assert next(s.position for s in moved.sequences if s.symbol.startswith('waste')).position=='90'
    assert next(s.position for s in original.sequences if s.symbol.startswith('waste')).labware_id!='support'


def test_volume_flow_and_native_mix_count_affect_time_without_summing_parallel_lanes():
    result = compile_staged(count=8)
    phase = next(p for c in HamiltonHeadSelection().choose(result.fragments,result.profile)
                 for p in c.phases if p.members[0][1].native_action=='aspirate')
    table = timing_settings()
    model = {'overhead_seconds': 3, 'flow_uL_s': 25}
    table['call_seconds']['head96']['aspirate'] = model
    table['call_seconds']['channels']['aspirate'] = model
    timing = PipettingTiming.from_settings(table)
    assert timing.phase_seconds(phase) == 5  # 3 + 50/25, for all 8 lanes together
    f, a = phase.members[0]
    mixed = replace(a,arguments=tuple(replace(p,value=2 if p.name=='mixCycles' else 25)
        if p.name in ('mixCycles','mixVolume') else p for p in a.arguments))
    assert timing.phase_seconds(replace(phase,members=((f,mixed),))) == 9  # 3 + (50+2*2*25)/25


def test_wrong_target_order_cannot_be_fixed_by_tip_staging_alone():
    args = staging_input(count=16)
    args[3][-1]['position'] = '96'
    result, _, _ = build_program_bundle_preparer().compile(*args)
    # First eight can still use the head. The incompatible second column cannot.
    assert all(m.function_name=='Channel_Aspirate_002' for m in result.source_mapping
               if m.native_action=='aspirate' and int(m.step_id[4:]) >= 8)


def test_cost_table_coverage_and_report_expose_unknowns_and_switches():
    from culsma_driver_hamilton.instruments.pipetting.multichannel_emission import HamiltonMultichannelEmission
    result = compile_staged(count=16)
    choices = HamiltonHeadSelection().choose(result.fragments,result.profile)
    phases = tuple(p for c in choices for p in c.phases)
    timing = PipettingTiming.from_settings(timing_settings())
    assert timing.covers(phases)
    total, switches, final_head = schedule_cost(phases,False,timing,1)
    report = json.loads(HamiltonMultichannelEmission().selection_report(choices).content)
    assert total == sum(c['estimated_seconds'] for c in report['choices'])
    assert switches == sum(c['head_switches'] for c in report['choices']) and final_head
    assert total == sum(timing.phase_seconds(p) for p in phases)+switches*timing.head_change_seconds
    table = timing_settings(); del table['call_seconds']['channels']['tip_return']
    assert not PipettingTiming.from_settings(table).covers(phases)


def test_tip_staging_candidate_generation_preserves_input_inventory():
    from copy import deepcopy
    from culsma_driver_hamilton.instruments.pipetting.tip_staging import HamiltonTipStaging
    result = compile_staged(count=9,slots=[1,3,7,9,25,48,59,80,96],timing=timing_settings(channel_liquid=100))
    before = deepcopy(result.profile)
    choices = HamiltonTipStaging().candidates(result.fragments,result.profile,HamiltonHeadSelection())
    assert len(choices)==1 and result.profile == before
    prepared = [p for p in choices[0] if p.purpose=='tip_staging']
    assert sum(len(p.members) for p in prepared if p.members[0][1].native_action=='tip_pickup') == 9
    with pytest.raises(ValueError,match='exactly one'):
        HamiltonTipStaging().plan_tip_moves(result.fragments,(),result.profile)
