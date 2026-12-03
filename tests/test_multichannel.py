"""Actual generated SDK masks/arrays, independent of GUI or physical hardware."""
from copy import deepcopy
import re
import pytest
from processing_fixture import ProgramBundleFixture
from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.compilation_artifacts import validate_compilation_result


def multichannel_inputs(count=8, volumes=None):
    program,layout,execution,bindings=ProgramBundleFixture.inputs()
    layout['labware']['source']={'model':'Ham_DW_Rgt_96_L','carrier':'plates','site':'2'}
    execution['capacities_uL']['source']=2000
    execution['tips']['available_positions']=[str(i+1) for i in range(count)]
    execution['channel'].update(installed_indices=list(range(1,9)),available_indices=list(range(1,9)))
    program={'containers':[],'transfers':[],'material_snapshots':[],'channel_batches':{
        'schema':'culsma_channel_batches_v1','batches':[]}}
    bindings=[]
    for i in range(count):
        for role in ('source','target'):
            identity=f'{role}{i}'
            program['containers'].append({'container_id':identity,'allocation_id':identity,'kind':'tube','capacity_uL':2000})
            bindings.append({'container_id':identity,'allocation_id':identity,'labware':role,'position':str(i+1)})
        program['transfers'].append({'step_id':f'step{i}','target':{'container_id':f'target{i}'},
            'aliquots':[{'source':{'container_id':f'source{i}'},'volume_uL':volumes[i] if volumes else 50}],
            'span':None,'requirements':[],'constraint_options':[],'environment_requirements':[]})
    for i in range(0,count,8):
        program['channel_batches']['batches'].append([{'step_id':f'step{n}','channel':n-i+1} for n in range(i,min(i+8,count))])
    return program,layout,execution,bindings


def test_eight_channels_are_one_native_aspirate_and_dispense_with_individual_volumes():
    result,_,_=build_program_bundle_preparer().compile(*multichannel_inputs(volumes=[20,30,40,50,60,70,80,90]))
    validate_compilation_result(result)
    source=next(a.content.decode() for a in result.artifacts if a.name==result.entrypoint)
    assert source.count('stepResults = CulsmaPipetting::Channel_Aspirate_002(')==1
    assert source.count('stepResults = CulsmaPipetting::Channel_Dispense_002(')==1
    assert '"11111111"' in source
    asp=[m for m in result.source_mapping if m.native_action=='aspirate']
    assert len({m.hsl_line for m in asp})==1
    assert [m.channel_index for m in asp]==list(range(1,9))
    assert [m.volume_uL for m in asp]==[20,30,40,50,60,70,80,90]


def simulate_compilation(result):
    from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor, HamiltonTransferSimulationInteractor
    from culsma_driver_hamilton.simulation.models import SimulationCompatibilityProfile, SimulationState
    profile=SimulationCompatibilityProfile('eight-channel-test',1,'10','300','0.1','300',('Water',),('2.5',),('5',),available_channels=tuple(range(1,9)))
    method=HamiltonMethodDecodeInteractor().decode(result.artifacts,result.entrypoint,profile)
    sources={a.location for a in method.actions if a.kind=='aspirate'}
    destinations={a.location for a in method.actions if a.kind=='dispense'}
    state=SimulationState(vessels={p:{'capacity_uL':'2000','volume_uL':'1000' if p in sources else '0'} for p in sources|destinations},
        aliases={p:p for p in sources|destinations}, available_tips=list({a.location for a in method.actions if a.kind=='tip_pickup'}),
        waste_positions=list({a.location for a in method.actions if a.kind=='tip_eject'}))
    simulator=HamiltonTransferSimulationInteractor()
    events=[simulator.apply(a,state,profile) for a in method.actions]
    return method,state,events


def test_local_model_executes_all_channel_volumes():
    result,_,_=build_program_bundle_preparer().compile(*multichannel_inputs(volumes=[20,30,40,50,60,70,80,90]))
    method,state,events=simulate_compilation(result)
    assert len(state.channels)==8
    assert not state.tip_attached and float(state.channel_volume_uL)==0
    for i,volume in enumerate(range(20,100,10),1):
        assert float(state.vessels[f'target/{i}']['volume_uL'])==volume
        assert float(state.vessels[f'source/{i}']['volume_uL'])==1000-volume
    assert len([e for e in events if e.get('channel')])==32


def test_partial_channels_and_multiple_batches_preserve_every_member():
    result,_,_=build_program_bundle_preparer().compile(*multichannel_inputs(count=20))
    method,state,events=simulate_compilation(result)
    assert len([a for a in method.actions if a.kind=='aspirate'])==20
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==3
    assert sum(float(v['volume_uL']) for k,v in state.vessels.items() if k.startswith('target/'))==1000


def test_scalar_aspiration_can_join_parallel_dispense():
    args=list(multichannel_inputs())
    for i,binding in enumerate([b for b in args[3] if b['labware']=='source']):
        binding['position']=str(i*8+1) # horizontal source row, vertical destination column
    result,_,_=build_program_bundle_preparer().compile(*args)
    method,state,_=simulate_compilation(result)
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==8
    assert len({a.line for a in method.actions if a.kind=='dispense'})==1
    assert len(state.used_tips)==8


def test_parallel_aspiration_then_serial_pooling_preserves_the_volume_sum():
    program,layout,execution,bindings=multichannel_inputs()
    program['containers']=[c for c in program['containers'] if c['container_id'].startswith('source') or c['container_id']=='target0']
    bindings=[b for b in bindings if b['container_id'].startswith('source') or b['container_id']=='target0']
    for intent in program['transfers']:
        intent['target']['container_id']='target0'
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings)
    method,state,_=simulate_compilation(result)
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==1
    assert len({a.line for a in method.actions if a.kind=='dispense'})==8
    assert float(state.vessels['target/1']['volume_uL'])==400


def test_each_channel_reuses_its_tip_for_repeated_mixing():
    program,layout,execution,bindings=multichannel_inputs()
    program['containers']=[c for c in program['containers'] if c['container_id'].startswith('source')]
    bindings=[b for b in bindings if b['container_id'].startswith('source')]
    for i,intent in enumerate(program['transfers']):
        intent['target']['container_id']=f'source{i}'
        intent['aliquots']*=5
        intent['self_transfer_policy']='pipette_mix'
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings)
    method,state,_=simulate_compilation(result)
    assert len(state.used_tips)==8
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==5
    assert all(float(v['volume_uL'])==1000 for v in state.vessels.values())


def test_native_monitoring_preserves_all_channel_results_before_aborting():
    import json
    from culsma_driver_hamilton.venus.simulation.pipetting import PipettingEvidenceInteractor
    args=list(multichannel_inputs())
    args[2]['pipetting']['monitoring']={'aspiration':'disabled','liquid_level':'capacitive','submerge_depth_mm':2}
    result,_,_=build_program_bundle_preparer().compile(*args)
    contract=json.loads(next(a.content for a in result.artifacts if a.name=='pipetting-monitoring.json'))
    phases={}
    for a in contract['actions']:
        phases.setdefault(a['phase'],[]).append(a)
    lines=[]
    for phase in phases.values():
        lines += ['USER : Trace - complete; [CULSMA_PIPETTING] BEGIN '+a['token'] for a in phase]
        lines += ['USER : Trace - complete; [CULSMA_PIPETTING] RESULT '+a['token']+' error='+('70' if a['channel']=='3' and a['action']=='aspirate' else '0') for a in phase]
        if phase[0]['action']=='aspirate':break
    evidence=PipettingEvidenceInteractor().evaluate(contract,lines,'physical')
    assert evidence['status']=='failed'
    assert len(evidence['faults'])==1 and evidence['faults'][0]['channel']=='3'
    assert len([a for a in evidence['actions'] if a['action']=='aspirate'])==8
    source=next(a.content.decode() for a in result.artifacts if a.name==result.entrypoint)
    assert 'monitoringPhaseError=1' in source


def test_channel_receipts_do_not_mark_unfinished_members_complete():
    import json
    from types import SimpleNamespace
    from culsma_driver_hamilton.compilation_artifacts import build_compilation_manifest
    from culsma_driver_hamilton.models import MethodArtifact
    from culsma_driver_hamilton.operations.pipetting.channel_receipts import HamiltonChannelReceipts
    result,_,_=build_program_bundle_preparer().compile(*multichannel_inputs())
    _,_,events=simulate_compilation(result)
    raw=json.dumps(build_compilation_manifest(result)).encode()
    prepared=SimpleNamespace(artifacts=(MethodArtifact('hamilton-method-manifest.json','application/json',raw,''),))
    # Model interruption after channel two's eject; later channels remain uncertain.
    cutoff=next(i for i,e in enumerate(events) if e['kind']=='tip_eject' and e['channel']==2)
    outcomes=HamiltonChannelReceipts().member_outcomes(prepared,'unknown',{'source':'local_model','action_results':events[:cutoff+1]})
    assert outcomes=={f'step{i}':'completed' if i<2 else 'unknown' for i in range(8)}


def test_multiple_sources_in_one_statement_keep_aliquot_identity():
    program,layout,execution,bindings=multichannel_inputs(count=10)
    transfer=deepcopy(program['transfers'][0])
    transfer['aliquots']=[i['aliquots'][0] for i in program['transfers']]
    program['transfers']=[transfer]
    program['channel_batches']['batches']=[[
        {'step_id':'step0','channel':i-start+1,'aliquot_index':i}
        for i in range(start,min(start+8,10))] for start in range(0,10,8)]
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings)
    validate_compilation_result(result)
    method,state,_=simulate_compilation(result)
    # First eight sources are a column; remaining two start the next column.
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==2
    assert float(state.vessels['target/1']['volume_uL'])==500
    assert sorted({m.aliquot_index for m in result.source_mapping})==list(range(10))


@pytest.mark.parametrize("raised", [False, True])
def test_five_separate_mix_statements_per_lane_reuse_eight_tips(raised):
    program,layout,execution,bindings=multichannel_inputs()
    base=program['transfers']
    for i,intent in enumerate(base):
        intent['target']['container_id']=f'source{i}'
        intent['self_transfer_policy']='pipette_mix'
    program['transfers']=[]
    program['channel_batches']['batches']=[]
    for repeat in range(5):
        batch=[]
        for channel,intent in enumerate(base,1):
            copied=deepcopy(intent)
            copied['step_id']+=f'_round{repeat}'
            program['transfers'].append(copied)
            batch.append({'step_id':copied['step_id'],'channel':channel})
        program['channel_batches']['batches'].append(batch)
    clearances = ({'step0_round0': {'pipette_traverse': {'begin_min_tip_z_mm': 260.2, 'end_min_tip_z_mm': 263.0}}} if raised else None)
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings,clearances=clearances)
    validate_compilation_result(result)
    if raised:
        assert result.fragments[8].pipette_traverse.end_min_tip_z_mm == 263.0
        assert result.fragments[9].pipette_traverse is None  # No cross-channel state leak.
    method,state,_=simulate_compilation(result)
    assert len(state.used_tips)==8
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==5
    assert all(float(v['volume_uL'])==1000 for v in state.vessels.values())


def test_sparse_installed_channels_use_real_indices():
    program,layout,execution,bindings=multichannel_inputs(count=3)
    execution['channel'].update(installed_indices=[1,3,5],available_indices=[1,3,5])
    for i,member in enumerate(program['channel_batches']['batches'][0]):
        member['channel']=2*i+1
    for binding in bindings:
        binding['position']=str(2*int(binding['position'])-1)
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings)
    method,state,_=simulate_compilation(result)
    assert {a.channel_index for a in method.actions if a.channel_index}=={1,3,5}
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==1


def test_seventy_two_members_use_nine_column_calls():
    result,_,_=build_program_bundle_preparer().compile(*multichannel_inputs(count=72))
    method,state,_=simulate_compilation(result)
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==9
    assert len(state.used_tips)==72


def test_channel_capacity_creates_multiple_strokes_without_losing_volume():
    program,layout,execution,bindings=multichannel_inputs(volumes=[500]*8)
    execution['tips']['available_positions']=[str(i+1) for i in range(16)]
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings)
    method,state,_=simulate_compilation(result)
    assert len({a.line for a in method.actions if a.kind=='aspirate'})==2
    assert all(float(v['volume_uL'])==500 for v in state.vessels.values())
    assert len(state.used_tips)==16


def test_missing_tip_fault_keeps_other_channel_inventory_separate():
    from culsma_driver_hamilton.simulation.interactors import HamiltonTransferSimulationInteractor
    from culsma_driver_hamilton.simulation.models import SimulationError,SimulationState,SimulationCompatibilityProfile
    import pytest
    result,_,_=build_program_bundle_preparer().compile(*multichannel_inputs())
    method,_,_=simulate_compilation(result)
    actions=[a for a in method.actions if a.kind=='tip_pickup']
    profile=SimulationCompatibilityProfile('test',1,'10','300','0.1','300',('Water',),('2.5',),('5',),available_channels=tuple(range(1,9)))
    state=SimulationState(vessels={},aliases={},waste_positions=[],available_tips=[a.location for a in actions if a.channel_index!=3])
    model=HamiltonTransferSimulationInteractor()
    model.apply(actions[0],state,profile);model.apply(actions[1],state,profile)
    with pytest.raises(SimulationError):model.apply(actions[2],state,profile)
    assert state.channels['1']['tip_attached'] and state.channels['2']['tip_attached']
    assert not state.channels['3']['tip_attached']


def test_execution_report_counts_native_work_not_simulator_time():
    report=build_program_bundle_preparer().prepare(*multichannel_inputs())['report']['channel_execution']
    assert report['native_calls']['aspirate']==1
    assert report['channel_actions']['aspirate']==8
    assert report['tips_picked']==8 and report['duration_seconds'] is None


def test_local_model_checks_generated_position_geometry_independently():
    import pytest
    from culsma_driver_hamilton.simulation.channels import native_channel_coordinates,validate_channel_geometry
    from culsma_driver_hamilton.simulation.models import SimulationError
    result,_,_=build_program_bundle_preparer().compile(*multichannel_inputs())
    native=next(a.content for a in result.artifacts if a.name=='layout_generated.lay')
    coordinates=native_channel_coordinates(native)
    validate_channel_geometry([1,2],['source/1','source/2'],coordinates)
    with pytest.raises(SimulationError,match='HAM_LOCAL_CHANNEL_GEOMETRY_INVALID'):
        validate_channel_geometry([1,2],['source/1','source/9'],coordinates)
    with pytest.raises(SimulationError,match='HAM_LOCAL_CHANNEL_GEOMETRY_INVALID'):
        validate_channel_geometry([1,3],['source/1','source/2'],coordinates)


def test_scalar_fallback_uses_an_available_channel():
    program,layout,execution,bindings=multichannel_inputs(count=1)
    program.pop('channel_batches')
    execution['channel'].update(installed_indices=[1,3],available_indices=[3])
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings)
    assert {m.channel_index for m in result.source_mapping}=={3}


def test_raised_plate_preserves_eight_channels_and_retracts_each_phase():
    from culsma_driver_hamilton.operations.pipetting.traverse import MountedTravel
    preparer = build_program_bundle_preparer()
    preparer.mounted_travel = MountedTravel(182.7, 205.7, 25, 42.5, 10)
    result, _, _ = preparer.compile(*multichannel_inputs(), mounted_steps=tuple(f'step{i}' for i in range(8)))
    validate_compilation_result(result)
    method, state, _ = simulate_compilation(result)
    aspirates = [a for a in method.actions if a.kind == 'aspirate']
    assert {a.channel_index for a in aspirates} == set(range(1, 9))
    assert len({a.line for a in aspirates}) == 1
    moves = [a for a in method.actions if a.kind == 'mounted_move']
    assert all(dict(a.parameters)['height_mm'] == '260.2' for a in moves)
    assert {a.channel_index for a in moves} == set(range(1, 9))
    assert len([a for a in method.actions if a.kind == 'mounted_retract']) == 24
    assert all(float(state.vessels[f'target/{i}']['volume_uL']) == 50 for i in range(1, 9))


def test_raised_sparse_channels_without_channel_one_and_scalar_source_access():
    args = list(multichannel_inputs(3))
    args[2]['channel']['available_indices'] = [2, 4, 6]
    for i, member in enumerate(args[0]['channel_batches']['batches'][0]):
        member['channel'] = [2, 4, 6][i]
    for i, binding in enumerate(b for b in args[3] if b['labware'] == 'source'):
        binding['position'] = str(i * 8 + 1)
    for i, binding in enumerate(b for b in args[3] if b['labware'] == 'target'):
        binding['position'] = str(1 + i * 2)
    result, _, _ = build_program_bundle_preparer().compile(*args, clearances={
        'step0': {'pipette_traverse': {'begin_min_tip_z_mm': 260.2, 'end_min_tip_z_mm': 263.0}}})
    validate_compilation_result(result)
    method, state, _ = simulate_compilation(result)
    assert {a.channel_index for a in method.actions if a.kind == 'aspirate'} == {2, 4, 6}
    assert len({a.line for a in method.actions if a.kind == 'aspirate'}) == 3
    assert len({a.line for a in method.actions if a.kind == 'dispense'}) == 1
    assert len(state.used_tips) == 3


@pytest.mark.parametrize('fault', ['missing_retract', 'low_retract', 'wrong_destination', 'wrong_mask'])
def test_model_rejects_broken_emitted_raised_routes(fault):
    from dataclasses import replace
    from culsma_driver_hamilton.hsl import make_hsl_artifact
    from culsma_driver_hamilton.simulation.models import SimulationError
    args = list(multichannel_inputs())
    if fault in ('missing_retract', 'low_retract'):
        for i, binding in enumerate(b for b in args[3] if b['labware'] == 'target'):
            binding['position'] = str(i * 8 + 1)
    result, _, _ = build_program_bundle_preparer().compile(*args, clearances={
        'step0': {'pipette_traverse': {'begin_min_tip_z_mm': 260.2, 'end_min_tip_z_mm': 260.2}}})
    artifact = next(a for a in result.artifacts if a.name == result.entrypoint)
    lines = [line for line in artifact.content.decode().splitlines() if not line.startswith('// $$author=')]
    if fault in ('missing_retract', 'low_retract'):
        index = [i for i, s in enumerate(lines) if '::MountedRetract(' in s][1]
        if fault == 'missing_retract':
            del lines[index]
        else:
            lines[index] = lines[index].replace('260.2', '245.0')
    else:
        i = next(i for i, s in enumerate(lines) if '::MountedTraverse(' in s)
        lines[i] = lines[i].replace('channelPositions1', 'channelPositions0') if fault == 'wrong_destination' else lines[i].replace('11111111', '01111111')
    mutated = make_hsl_artifact(result.entrypoint, lines)
    result = replace(result, artifacts=tuple(mutated if a.name == result.entrypoint else a for a in result.artifacts))
    with pytest.raises(SimulationError):
        simulate_compilation(result)


def test_explicit_channel_reuse_finishes_each_tip_cycle_before_the_next():
    program, layout, execution, bindings = multichannel_inputs(2)
    for member in program['channel_batches']['batches'][0]:
        member['channel'] = 2
    result, _, _ = build_program_bundle_preparer().compile(program, layout, execution, bindings)
    method, state, _ = simulate_compilation(result)
    assert {a.channel_index for a in method.actions if a.kind == 'aspirate'} == {2}
    assert len(state.used_tips) == 2
    assert float(state.vessels['target/1']['volume_uL']) == float(state.vessels['target/2']['volume_uL']) == 50
