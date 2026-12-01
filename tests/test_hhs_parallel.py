from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_hhs_pool import pool_station, native_station
from culsma_driver_hamilton.interactors.hhs_parallel_interactor import HamiltonHHSParallelInteractor, HHSWave
from culsma_driver_hamilton.interactors.execution_batch_interactor import HamiltonExecutionBatchInteractor
from culsma_driver_hamilton.interactors.hhs_method_interactor import HamiltonHHSMethodInteractor
from culsma_driver_hamilton.operations import ResolvedContainerRef
from culsma_driver_hamilton.processing_models import HamiltonOrbitalShakeIntent, HamiltonThermalHoldIntent
from culsma_driver_hamilton.simulation.hhs_parallel import HHSParallelDecode, HHSWaveReader, HHSParallelSimulation
from culsma_driver_hamilton.simulation.models import SimulationError


def operations_for(bindings, count=4, seconds=10, action='shake'):
    return tuple(SimpleNamespace(intent=(
        HamiltonThermalHoldIntent(f'hold/round/{i}',(b.reference,),37,seconds) if action=='heat' else
        HamiltonOrbitalShakeIntent(f'hold/round/{i}',(b.reference,),500,seconds,37 if action=='heated_shake' else None)),
        bindings=bindings, description={'parent_effect_id':'effect','module_id':f'hhs_{i%count}'})
        for i,b in enumerate(bindings))


def batch_text(prepared):
    return next(a.content.decode('latin1') for a in prepared.artifacts if a.name==prepared.report['entrypoint'])


@pytest.mark.parametrize('count,plates',[(2,3),(4,8),(4,9),(8,16),(4,36)])
@pytest.mark.parametrize('action',['shake','heat','heated_shake'])
def test_independent_timers_overlap_and_capacity_creates_more_waves(tmp_path,count,plates,action):
    device,backend,bindings=pool_station(tmp_path,count,min(plates,8))
    loads=[bindings[i%len(bindings)] for i in range(plates)]
    ops=operations_for(loads,count,action=action)
    prepared=device.prepare_batch('batch',ops)
    result=backend.execute(prepared,'trial')
    assert result.outcome=='completed', result
    state=backend.snapshot()['state']
    assert Decimal(state['virtual_time_seconds'])==((plates+count-1)//count)*10
    events=result.evidence['action_results']
    assert max(len(e.get('active_modules',[])) for e in events)==count
    assert state['hhs_cycle_count']==plates
    assert all(v['hhs_connected'] is False for v in state['hhs_device_states'].values())
    assert all(v=='deck:'+p for p,v in state['plate_locations'].items())
    assert len(prepared.report['hhs_parallel_waves'])==plates//count
    # No unloading/robot movement while another device is still treating a plate.
    for event in events:
        if event['kind']=='hhs_fixture_leave': assert not event.get('active_modules')
    text=batch_text(prepared)
    assert text.count('HamiltonHeaterShaker3G::InitializeDevices(')==(plates+count-1)//count


def test_os_assignment_reaches_parallel_native_timing(tmp_path):
    planning=pytest.importorskip('culsma_os.scheduler.rounds.planning')
    from culsma_os.device_manager.instruments.execution import InstrumentExecutionRouterInteractor
    from culsma_os.device_manager.instruments.shaker.interactors import ShakerExecutionPreparationInteractor
    from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
    device,backend,bindings=pool_station(tmp_path)
    intent=HamiltonOrbitalShakeIntent('shake',tuple(b.reference for b in bindings),500,15)
    cap=HamiltonProcessingConfigurationInteractor().capabilities(device.configuration)['orbital_shake']
    rounds=planning.ProcessingPoolPlanner().plan(intent,SimpleNamespace(bindings=bindings),
        SimpleNamespace(processing_modules=lambda _:cap),
        InstrumentExecutionRouterInteractor({'orbital_shake':ShakerExecutionPreparationInteractor(None)}))
    prepared=device.prepare_batch('batch',rounds.operations('effect',bindings))
    assert len(prepared.report['hhs_parallel_waves'])==2
    assert backend.execute(prepared,'run').outcome=='completed'
    assert Decimal(backend.snapshot()['state']['virtual_time_seconds'])==30  # not 8 * 15


def test_groups_do_not_cross_effects_loads_devices_or_conditions(tmp_path):
    device,_,bindings=pool_station(tmp_path)
    ops=operations_for(bindings)
    module={'step_settings':{o.intent.step_id:device.heater_shakers[i%4].settings for i,o in enumerate(ops)},
            'step_labware':{o.intent.step_id:bindings[i].labware for i,o in enumerate(ops)}}
    planner=HamiltonHHSParallelInteractor()
    assert planner.waves(ops,['hhs']*8,{'hhs':module})==(HHSWave((0,1,2,3)),HHSWave((4,5,6,7)))
    distinct=tuple(SimpleNamespace(**{**vars(o),'description':{**o.description,'parent_effect_id':str(i)}}) for i,o in enumerate(ops))
    assert planner.waves(distinct,['hhs']*8,{'hhs':module})==()
    no_parent=tuple(SimpleNamespace(**{**vars(o),'description':{'module_id':o.description['module_id']}}) for o in ops)
    assert planner.waves(no_parent,['hhs']*8,{'hhs':module})==()
    mixed=list(ops);mixed[2]=SimpleNamespace(**{**vars(ops[2]),'intent':replace(ops[2].intent,duration_seconds=1)})
    assert planner.waves(mixed,['hhs']*8,{'hhs':module})[0]==HHSWave((0,1))
    # A pipetting/other step is a barrier even if the caller repeats a parent id.
    assert planner.waves(ops,['hhs','hhs','transfer','hhs','hhs','hhs','hhs','hhs'],{'hhs':module})==(HHSWave((0,1)),HHSWave((3,4,5,6)))
    module['step_labware'][ops[1].intent.step_id]=bindings[0].labware
    assert all(not {0,1}<=set(w.indices) for w in planner.waves(ops,['hhs']*8,{'hhs':module}))


def test_separate_connections_are_initialized_once_and_handles_survive(tmp_path):
    def configure(c):
        for i,s in enumerate(c['processing']['hhs']):
            s.update(peripherybox_node='B'+str(i%2+1),device_count=2,device_index=i//2+1)
    device,backend,bindings=pool_station(tmp_path,4,4,configure)
    prepared=device.prepare_batch('batch',operations_for(bindings))
    text=batch_text(prepared)
    assert text.count('InitializeDevices(')==2
    assert text.count('SetPeripheryBoxNodeName("B1")')==1
    assert text.count('SetPeripheryBoxNodeName("B2")')==1
    result=backend.execute(prepared,'run')
    assert result.outcome=='completed'
    assert max(len(e.get('active_modules',[])) for e in result.evidence['action_results'])==4


@pytest.mark.parametrize('seconds',[0.25,3601,7201])
def test_fractional_and_long_holds_do_not_gain_a_parallel_only_limit(tmp_path,seconds):
    device,backend,bindings=pool_station(tmp_path,2,2)
    prepared=device.prepare_batch('batch',operations_for(bindings,2,seconds))
    assert backend.execute(prepared,'run').outcome=='completed'
    assert Decimal(backend.snapshot()['state']['virtual_time_seconds'])==Decimal(str(seconds))


@pytest.mark.parametrize('mutation',[
    ('hhsDevice1=hhsDevices.GetAt(1);','hhsDevice1=hhsDevices.GetAt(0);'),
    ('Check("TIMER",hhsTimer1.SetTimer(10));','Check("TIMER",hhsTimer0.SetTimer(10));'),
    ('Check("STOP",HamiltonHeaterShaker3G::StopShaker(hhsDevice0));',''),
    ('StopHHSForCleanup(hhsActiveIds.GetAt(hhsCleanupIndex));',''),
    ('timer hhsTimer1;',''),
    ('Check("LOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsDevice1,hslTrue));',''),
])
def test_corrupted_identity_timing_or_cleanup_is_rejected_before_execution(tmp_path,mutation):
    device,backend,bindings=pool_station(tmp_path,2,2)
    prepared=device.prepare_batch('batch',operations_for(bindings,2))
    artifacts=[]
    for a in prepared.artifacts:
        if a.name==prepared.report['entrypoint']:
            changed=a.content.replace(mutation[0].encode(),mutation[1].encode())
            assert changed!=a.content
            a=replace(a,content=changed,sha256=sha256(changed).hexdigest())
        artifacts.append(a)
    before=backend.snapshot()
    assert backend.execute(replace(prepared,artifacts=tuple(artifacts)),'bad').outcome=='rejected'
    assert backend.snapshot()==before


def test_interruption_preserves_all_active_devices_and_never_dispatches_next_wave(tmp_path):
    device,backend,bindings=pool_station(tmp_path)
    prepared=device.prepare_batch('batch',operations_for(bindings))
    profile,_=backend.initialize()
    decoded=backend.decoder.decode(prepared.artifacts,prepared.report['entrypoint'],profile)
    backend.interrupt_after=next(i for i,a in enumerate(decoded.actions) if a.kind=='hhs_timer_wait')
    result=backend.execute(prepared,'interrupted')
    assert result.outcome=='unknown'
    state=backend.snapshot()['state']
    assert len(state['hhs_device_states'])==4
    assert all(s['hhs_shaking_rpm']==500 for s in state['hhs_device_states'].values())
    assert all(state['plate_locations'][f'plate_{i}']==f'deck:plate_{i}' for i in range(4,8))
    before=backend.snapshot()
    assert backend.execute(prepared,'interrupted').outcome=='unknown'
    assert backend.snapshot()==before


@pytest.mark.parametrize('mode',['physical','simulation'])
def test_native_robot_loading_and_unloading_surround_concurrent_treatment(mode):
    config=native_station();config['mode']=mode
    first=config['processing']['hhs']
    config['processing']['hhs']=[{**first,'module_id':f'hhs_{i}','device_index':i+1,'device_count':4,'transport_endpoint':f'dock_{i}'} for i in range(4)]
    bindings=[SimpleNamespace(reference=ResolvedContainerRef(f'plate_{i}')) for i in range(8)]
    ops=operations_for(bindings)
    module={'step_settings':{o.intent.step_id:config['processing']['hhs'][i%4] for i,o in enumerate(ops)},
            'step_labware':{o.intent.step_id:f'plate_{i}' for i,o in enumerate(ops)}}
    device=SimpleNamespace(configuration=config,heater_shaker=SimpleNamespace(emitter=HamiltonHHSMethodInteractor()),
                           convert_shaking_intent=lambda i:i)
    generated,*_=HamiltonExecutionBatchInteractor(device).emit(ops,['hhs']*8,{'hhs':module},
        SimpleNamespace(artifacts=()),None,SimpleNamespace(seconds=lambda value,_:value,traces=lambda _:[]))
    text=generated.content.decode('latin1')
    for begin in (0,4):
        wave=text.split(f'[CULSMA_HHS_WAVE] BEGIN {begin}')[1].split(f'[CULSMA_HHS_WAVE] END {begin}')[0]
        last_load=wave.index(f'SetDeckTransportRoute("plate_{begin+3}","dock_3")')
        assert last_load<wave.index('StartShaker(')
        last_stop=wave.index(f'Check("STOP",HamiltonHeaterShaker3G::StopShaker(hhsDevice{begin+3}))')
        assert last_stop<wave.index(f'SetDeckTransportRoute("dock_0","plate_{begin}")')
        assert wave.count('InitializeDevices(')==1
        assert wave.index('Terminate();')>wave.index(f'SetDeckTransportRoute("dock_3","plate_{begin+3}")')
    assert text.count('SetSimulation(hslFalse)' if mode=='physical' else 'SetSimulation(hslTrue)')==2


def test_public_decoder_and_clock_helpers(tmp_path):
    device,backend,bindings=pool_station(tmp_path,2,2)
    prepared=device.prepare_batch('batch',operations_for(bindings,2))
    profile,ledger=backend.initialize()
    source=backend.decoder.source(next(a.content for a in prepared.artifacts if a.name==prepared.report['entrypoint']))
    decoder=HHSParallelDecode()
    scaffold,slots=decoder.framework(source)
    assert slots=={0,1} and len(scaffold)<len(source)
    cursor=next(i for i,(_,line) in enumerate(source) if line.startswith('Trace("[CULSMA_HHS_WAVE] BEGIN'))
    actions,consumed=decoder.decode(source,cursor,profile,slots)
    assert consumed>0 and actions[-1].kind=='hhs_disconnect'
    from culsma_driver_hamilton.simulation.models import SimulationState
    state=SimulationState(**ledger['state'])
    for a in actions:
        HHSParallelSimulation().apply(a,state,backend.action_profile(a,profile))
    assert Decimal(state.virtual_time_seconds)==10
    reader=HHSWaveReader([(1,'x'),(2,'value=3')],0)
    assert reader.peek()=='x'
    reader.take('x')
    assert reader.match(r'value=(\d+)')[1]=='3'
    assert reader.number('0.25')==Decimal('0.25')
    with pytest.raises(SimulationError): reader.take('missing')
    with pytest.raises(SimulationError): reader.match('missing')


def test_acceleration_is_explicit_and_never_changes_physical_duration(tmp_path):
    def configure(c):
        c['execution_strategy']='batch'
        c['simulation_clock']={'mode':'accelerated','max_wait_seconds':1}
    device,backend,bindings=pool_station(tmp_path,2,2,configure)
    prepared=device.prepare_batch('batch',operations_for(bindings,2,120))
    assert 'requested_seconds=120.0 wall_clock_seconds=1.0' in batch_text(prepared)
    assert backend.execute(prepared,'run').outcome=='completed'
    assert Decimal(backend.snapshot()['state']['virtual_time_seconds'])==1
    from culsma_driver_hamilton.interactors.simulation_clock_interactor import HamiltonSimulationClockInteractor
    clock=HamiltonSimulationClockInteractor({**device.configuration,'mode':'physical'})
    assert clock.seconds(120,'step')=='120'
    assert clock.traces('step')==[]


def test_parallel_emitter_public_helpers(tmp_path):
    from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
    device,_,bindings=pool_station(tmp_path,2,2)
    owner=HamiltonHHSParallelInteractor()
    ops=operations_for(bindings,2)
    settings={o.intent.step_id:device.heater_shakers[i].settings for i,o in enumerate(ops)}
    wave=HHSWave((0,1))
    assert owner.connection_groups(wave,ops,settings)==([0,1],)
    assert owner.temperature(ops[0].intent,device.convert_shaking_intent) is None
    assert owner.temperature(HamiltonThermalHoldIntent('t',(bindings[0].reference,),37,2),None)==37
    assert len(owner.declarations((wave,)))==4
    assert owner.cleanup_declarations()==['variable hhsActiveIds[];','variable hhsCleanupIndex(0);']
    assert 'CleanupHHS();' in owner.cleanup_call()
    assert 'StopHHSForCleanup(hhsActiveIds.GetAt(hhsCleanupIndex));' in owner.cleanup_functions()
    lines=owner.emit(wave,ops,{'step_settings':settings,'step_labware':{o.intent.step_id:b.labware for o,b in zip(ops,bindings)}},
        HamiltonExecutionContext('simulation'),SimpleNamespace(seconds=lambda n,_:n,traces=lambda _:[]),None,device.convert_shaking_intent)
    assert lines.index('Check("TIMER",hhsTimer1.SetTimer(10));')<lines.index('Check("WAIT_TIMER",hhsTimer0.WaitTimer(hslFalse));')


def test_other_instrument_step_is_a_barrier_and_does_not_skip_hhs_cleanup(tmp_path):
    from culsma_driver_hamilton.processing_models import HamiltonCentrifugeIntent
    def configure(c):
        c['processing']['centrifuge']={'labware':['plate_0'],'module_id':'spin',
            'loading':'declared_simulation_fixture','adapter_id':'0','acceleration_percent':100,'deceleration_percent':100}
    device,backend,bindings=pool_station(tmp_path,2,2,configure)
    shake=operations_for(bindings,2,2)
    spin=SimpleNamespace(intent=HamiltonCentrifugeIntent('spin',(bindings[0].reference,),250,'g',2),bindings=bindings,description={})
    second=tuple(SimpleNamespace(**{**vars(o),'intent':replace(o.intent,step_id=o.intent.step_id+'-after'),
                  'description':{**o.description,'parent_effect_id':'after_spin'}}) for o in shake)
    prepared=device.prepare_batch('batch',(*shake,spin,*second))
    text=batch_text(prepared)
    assert text.index('if(hhsOpen==hslTrue) { CleanupHHS();')<text.index('if(higOpen==hslTrue) { higResult=')
    assert len(prepared.report['hhs_parallel_waves'])==2
    assert backend.execute(prepared,'run').outcome=='completed'
    assert Decimal(backend.snapshot()['state']['virtual_time_seconds'])==6
