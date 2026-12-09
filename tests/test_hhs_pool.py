from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest
from test_processing_load_sequence import station
from test_hhs_rounds import station as native_station
from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
from culsma_driver_hamilton.instruments.heater_shaker.pool import HamiltonHHSPoolInteractor
from culsma_driver_hamilton.instruments.heater_shaker.interactors import HamiltonHeaterShakerConfigurationInteractor
from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
from culsma_driver_hamilton.interactors.simulation_loading_interactor import HamiltonSimulationLoadingInteractor
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.operations import ResolvedContainerRef
from culsma_driver_hamilton.processing_models import HamiltonOrbitalShakeIntent, HamiltonThermalHoldIntent
from culsma_driver_hamilton.simulation.interactors import HamiltonLocalSimulationInteractor
from culsma_driver_hamilton.simulation.repository import FileHamiltonSimulationRepository


def pool_station(tmp_path, count=4, plates=8, configure=None):
    original, _, bindings = station(tmp_path,'hhs')
    config = deepcopy(original.configuration)
    layout=config['layout']
    names=[f'plate_{i}' for i in range(plates)]
    layout['labware'].pop('batch_A'); layout['labware'].pop('batch_B')
    for i,name in enumerate(names):
        carrier=f'plates_{i//3}'
        layout['carriers'][carrier]={**layout['carriers']['plates'],'track':str(20+6*(i//3))}
        layout['labware'][name]={'model':'Ham_DW_Rgt_96_L','carrier':carrier,'site':str(i%3+1)}
    config['execution']['capacities_uL']={'source':60000,**dict.fromkeys(names,2000)}
    config['well_positions']={n:{'A1':'1'} for n in names}
    settings=config['processing']['hhs']
    config['processing']['hhs']=[{**settings,'labware':[names[0]],'module_id':f'hhs_{i}',
        'device_count':count,'device_index':i+1} for i in range(count)]
    if configure:
        configure(config)
    raw=json.loads((tmp_path/'loadout.json').read_text())
    raw['state']['vessels']={n:{'capacity_uL':'2000','volume_uL':'100'} for n in names}
    raw['state']['aliases']={n+'/1':n for n in names}
    HamiltonSimulationLoadingInteractor().configure_peripherals(raw,config)
    path=tmp_path/'pool.json';path.write_text(json.dumps(raw))
    (tmp_path/'pool').mkdir()
    backend=HamiltonLocalSimulationInteractor(FileHamiltonSimulationRepository(tmp_path/'pool'),path)
    device=HamiltonDeviceExecutionInteractor(original.preparer,config,backend)
    bindings=[SimpleNamespace(**{**vars(bindings[0]),'reference':ResolvedContainerRef(n),'labware':n,
        'carrier_instance_id':n,'carrier_id':n,'allocation_step_id':'alloc_'+n}) for n in names]
    return device,backend,bindings


@pytest.mark.parametrize('count,plates',[(1,3),(2,5),(4,8),(8,9)])
@pytest.mark.parametrize('action',['shake','heat'])
def test_configured_device_count_and_assignment_reach_native_commands(tmp_path,count,plates,action):
    device,backend,bindings=pool_station(tmp_path,count,plates)
    capabilities=HamiltonProcessingConfigurationInteractor().capabilities(device.configuration)
    assert len(capabilities['orbital_shake'])==count
    intent=(HamiltonOrbitalShakeIntent('shake',tuple(b.reference for b in bindings),500,2) if action=='shake' else
            HamiltonThermalHoldIntent('heat',tuple(b.reference for b in bindings),37,2))
    operations=tuple(SimpleNamespace(intent=replace(intent,step_id=f'shake/round/{i}',targets=(b.reference,)),
        bindings=bindings,description={'module_id':f'hhs_{i%count}'}) for i,b in enumerate(bindings))
    prepared=device.prepare_batch('batch',tuple(operations))
    expected=[f'hhs_{i%count}' for i in range(plates)]
    assert list(prepared.report['module_assignments'].values())==expected
    outcome=device.execute(prepared,'trial')
    assert outcome['outcome']=='completed',outcome
    events=backend.execute(prepared,'trial').evidence['action_results']
    assert [e['module_id'] for e in events if e['kind']=='hhs_connect']==expected
    assert backend.snapshot()['state']['hhs_cycle_count']==plates
    assert set(backend.snapshot()['state']['plate_locations'].values())=={'deck:'+b.labware for b in bindings}


def test_pool_identity_is_not_an_alias_for_the_first_device(tmp_path):
    device,backend,bindings=pool_station(tmp_path,4,8)
    intent=HamiltonOrbitalShakeIntent('shake',(bindings[-1].reference,),500,2)
    assert device.select_shaking_interactor(intent,bindings,'hhs_3').settings['device_index']==4
    with pytest.raises(MethodPreparationError) as error:
        device.select_shaking_interactor(intent,bindings,'missing')
    assert error.value.code=='HAM_HHS_MODULE_UNAVAILABLE'
    with pytest.raises(MethodPreparationError) as error:
        device.select_shaking_interactor(intent,bindings)
    assert error.value.code=='HAM_HHS_MODULE_UNAVAILABLE'
    op=SimpleNamespace(intent=intent,bindings=bindings,description={'module_id':'hhs_3'})
    prepared=device.prepare_batch('one',(op,))
    artifact=next(a for a in prepared.artifacts if a.name==prepared.report['entrypoint'])
    changed=artifact.content.replace(b'hhsSelected=hhsDevices.GetAt(3)',b'hhsSelected=hhsDevices.GetAt(0)')
    assert changed!=artifact.content
    tampered=replace(prepared,artifacts=tuple(replace(a,content=changed,sha256=sha256(changed).hexdigest()) if a is artifact else a for a in prepared.artifacts))
    before=backend.snapshot()
    assert backend.execute(tampered,'bad').outcome=='rejected'
    assert backend.snapshot()==before


def test_pool_validation_and_legacy_normalization():
    rules=HamiltonHHSPoolInteractor()
    config=native_station()
    assert len(rules.configurations(config))==1
    one=deepcopy(config['processing']['hhs'])
    config['processing']['hhs']=[one,{**one,'module_id':'other'}]
    with pytest.raises(MethodPreparationError) as error:
        rules.settings(config)
    assert error.value.code=='HAM_HHS_IDENTITY_DUPLICATE'
    config['processing']['hhs'][1].update(device_index=2,device_count=2,transport_endpoint='H2')
    config['layout']['layout']['objects'].append({**config['layout']['layout']['objects'][-1],'id':'H2','site':'54T-4'})
    config['processing']['hhs'][0]['device_count']=2
    normalized=HamiltonProcessingConfigurationInteractor().normalize(config)
    assert all('labware_models' in s and 'labware' not in s for s in normalized['processing']['hhs'])
    assert set(HamiltonHeaterShakerConfigurationInteractor().capabilities(normalized)['orbital_shake'])=={'hhs','other'}


def test_os_four_devices_eight_plates_carry_exact_assignment(tmp_path):
    planning=pytest.importorskip('culsma_os.scheduler.rounds.planning')
    from culsma_os.device_manager.instruments.execution import InstrumentExecutionRouterInteractor
    from culsma_os.device_manager.instruments.shaker.interactors import ShakerExecutionPreparationInteractor
    device,backend,bindings=pool_station(tmp_path)
    cap=HamiltonProcessingConfigurationInteractor().capabilities(device.configuration)['orbital_shake']
    intent=HamiltonOrbitalShakeIntent('shake',tuple(b.reference for b in bindings),500,2)
    router=InstrumentExecutionRouterInteractor({'orbital_shake':ShakerExecutionPreparationInteractor(None)})
    rounds=planning.ProcessingPoolPlanner().plan(intent,SimpleNamespace(bindings=bindings),
        SimpleNamespace(processing_modules=lambda _:cap),router)
    assert rounds.module_ids==tuple(f'hhs_{i}' for _ in range(2) for i in range(4))
    prepared=device.prepare_batch('batch',rounds.operations('effect',bindings))
    result=backend.execute(prepared,'trial')
    assert result.outcome=='completed'
    assert [e['module_id'] for e in result.evidence['action_results'] if e['kind']=='hhs_connect']==list(rounds.module_ids)


def test_independent_connections_and_interruption_preserve_device_identity(tmp_path):
    def configure(config):
        for entry in config['processing']['hhs']:
            entry.update(peripherybox_node='B'+str(entry['device_index']),device_count=1,device_index=1)
    device,backend,bindings=pool_station(tmp_path,4,8,configure)
    operations=tuple(SimpleNamespace(intent=HamiltonOrbitalShakeIntent(f'step{i}',(b.reference,),500,2),
        bindings=bindings,description={'module_id':f'hhs_{i%4}'}) for i,b in enumerate(bindings))
    prepared=device.prepare_batch('batch',operations)
    profile,_=backend.initialize()
    method=backend.decoder.decode(prepared.artifacts,prepared.report['entrypoint'],profile)
    backend.interrupt_after=next(i for i,a in enumerate(method.actions) if a.module_id=='hhs_1' and a.kind=='hhs_start_shaker')
    result=backend.execute(prepared,'interrupted')
    assert result.outcome=='unknown'
    assert {e['module_id'] for e in result.evidence['action_results'] if 'module_id' in e}=={'hhs_0','hhs_1'}
    assert backend.snapshot()['state']['hhs_module_id']=='hhs_1'
    before=backend.snapshot()
    assert backend.execute(prepared,'interrupted').outcome=='unknown'
    assert backend.snapshot()==before


@pytest.mark.parametrize('mode',['simulation','physical'])
def test_each_module_uses_its_own_native_exchange_endpoint(mode):
    from culsma_driver_hamilton.interactors.execution_batch_interactor import HamiltonExecutionBatchInteractor
    from culsma_driver_hamilton.instruments.heater_shaker.method import HamiltonHHSMethodInteractor
    config=native_station();config['mode']=mode
    first=config['processing']['hhs']
    entries=[{**first,'module_id':f'hhs_{i}','device_index':i+1,'device_count':4,'transport_endpoint':f'dock_{i}'} for i in range(4)]
    config['processing']['hhs']=entries
    ops=tuple(SimpleNamespace(intent=SimpleNamespace(step_id=f'r{i}',capability='thermal_hold',
        temperature_celsius=37,duration_seconds=2)) for i in range(8))
    module={**entries[0],'step_settings':{f'r{i}':entries[i%4] for i in range(8)},
            'step_labware':{f'r{i}':f'plate_{i}' for i in range(8)}}
    device=SimpleNamespace(configuration=config,heater_shaker=SimpleNamespace(emitter=HamiltonHHSMethodInteractor()))
    generated,*_=HamiltonExecutionBatchInteractor(device).emit(ops,['hhs']*8,{'hhs':module},
        SimpleNamespace(artifacts=()),None,SimpleNamespace(seconds=lambda value,_:value,traces=lambda _:[]))
    text=generated.content.decode('latin1')
    moves=[line.strip() for line in text.splitlines() if line.strip().startswith('SetDeckTransportRoute(')]
    assert moves==[f'SetDeckTransportRoute("{a}","{b}");' for i in range(8)
                   for a,b in [(f'plate_{i}',f'dock_{i%4}'),(f'dock_{i%4}',f'plate_{i}')]]
    assert text.count('SetSimulation(hslFalse)' if mode=='physical' else 'SetSimulation(hslTrue)')==8
    for i in range(4):
        assert text.count(f'hhsSelected=hhsDevices.GetAt({i});')==2


def test_instrument_catalogue_exposes_each_device_and_both_facets(tmp_path):
    pytest.importorskip('culsma_os')
    from culsma_driver_hamilton.integrations.culsma_os.interactors.module_methods import HamiltonModuleMethodInteractor
    from culsma_driver_hamilton.interactors.instrument_settings_interactor import HamiltonInstrumentSettingsInteractor
    device,_,_=pool_station(tmp_path)
    settings=list(HamiltonInstrumentSettingsInteractor(None).modules(device.configuration))
    assert {m for k,m,_,_ in settings if k=='hhs'}=={f'hhs_{i}' for i in range(4)}
    owner=HamiltonModuleMethodInteractor(device.configuration,device.revision,'layout')
    modules=owner.list_instrument_modules(device.configuration['device_id'])
    assert {m.module_id for m in modules if m.kind in ('shaker','temperature')}=={
        f'hhs_{i}:{kind}' for i in range(4) for kind in ('shaker','temperature')}


def test_configuration_can_remove_all_devices_and_rejects_malformed_entries(tmp_path):
    owner=HamiltonHHSPoolInteractor()
    assert owner.configurations({})==()
    assert owner.configurations({'processing':{'hhs':[]}})==()
    with pytest.raises(MethodPreparationError):
        owner.configurations({'processing':{'hhs':['wrong']}})
    device,_,_=pool_station(tmp_path,1,1,lambda c:c['processing'].update(hhs=[]))
    assert device.heater_shakers==() and device.heater_shaker.settings is None
    assert HamiltonProcessingConfigurationInteractor().capabilities(device.configuration)=={}


def test_pool_helpers_preserve_exact_profiles_and_mode(tmp_path):
    from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
    from culsma_driver_hamilton.simulation.hhs_pool import HHSPoolSimulation
    from culsma_driver_hamilton.simulation.models import SimulationError
    device,backend,bindings=pool_station(tmp_path,2,2)
    owner=HamiltonHHSPoolInteractor()
    settings=owner.settings(device.configuration)
    assert owner.select(device.heater_shakers,HamiltonOrbitalShakeIntent('s',(bindings[1].reference,),500,2),bindings,'hhs_1') is device.heater_shakers[1]
    lines=owner.prelude(settings[1],HamiltonExecutionContext('physical'))
    assert lines[0].endswith('SetSimulation(hslFalse);')
    assert lines[-1].endswith('hhsSelected=hhsDevices.GetAt(1);')
    assert HamiltonHeaterShakerConfigurationInteractor().module_capabilities(settings[1])['orbital_shake']['hhs_1']['plates_per_round']==1
    profile,_=backend.initialize()
    simulator=HHSPoolSimulation()
    selected=simulator.select(profile,'hhs_1','plate_1')
    assert selected.hhs.device_index==2 and selected.hhs.labware=='plate_1'
    raw=json.loads((tmp_path/'pool.json').read_text())['profile']['hhs_modules']
    assert simulator.modules(raw)==profile.hhs_modules
    assert simulator.profile(raw['hhs_0']).device_index==1
    for module,plate in [('absent','plate_1'),('hhs_1','absent')]:
        with pytest.raises(SimulationError): simulator.select(profile,module,plate)
    with pytest.raises(SimulationError): simulator.profile({**raw['hhs_0'],'labwares':['plate_0','plate_0']})
