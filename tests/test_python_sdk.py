"""Real SDK validation and serialization, with the VENUS network boundary replaced."""
import json
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

import pytest

sdk = pytest.importorskip('hamilton_venus')
pytest.importorskip('culsma_os')
from hamilton_venus.config import SdkConfig
from hamilton_venus.models import CommandResponse
from hamilton_venus.models.position import LabwareLayoutSpec
from hamilton_venus._internal._base_instrument_client import _InstrumentSyncClientBase
from culsma_os.program_manager.models import HostBuildContext
from culsma_driver_hamilton.integrations.culsma_os.python_sdk import HamiltonPythonSdkTrialFactory
from culsma_driver_hamilton.models import MethodPreparationError
from test_tip_selection import mixed_device, transfer_intent
from culsma_driver_hamilton.venus.python_sdk.plan import PythonSdkPlan
from culsma_driver_hamilton.venus.python_sdk.station import SdkStation, PlateGrip
from culsma_driver_hamilton.venus.python_sdk.backend import PythonSdkBackend


@pytest.fixture(params=[sdk.StarClient, sdk.VantageClient])
def trial(request, tmp_path):
    base, _, bindings = mixed_device(tmp_path)
    config = dict(base.configuration, execution_selection={'mode':'simulation', 'simulator':'python_sdk'})
    path = tmp_path / 'station.json'
    path.write_text(json.dumps(config))
    context = HostBuildContext(tmp_path / 'os.db', 'test-sdk', path, tmp_path, station_root=tmp_path)
    spec = LabwareLayoutSpec.from_definition({'rack_layout':{'rows':8,'columns':12}})
    client = request.param
    with patch('hamilton_venus._internal._base_instrument_client._AsyncInstrumentClient') as transport, \
         patch.object(client, 'get_labware_spec', return_value=spec), \
         patch.object(_InstrumentSyncClientBase, '_load_instrument_config', new=AsyncMock()):
        fake = transport.return_value
        fake.start = AsyncMock()
        fake.stop = AsyncMock()
        send = fake.venus.send_command = AsyncMock(return_value=CommandResponse(return_status='Success'))
        with client(SdkConfig(base_url='http://test.invalid:42400'), auto_connect=False,
                    simulate=True, run_log=False) as session:
            factory = HamiltonPythonSdkTrialFactory(session)
            device, snapshot, *_ = factory.build(context)
            assert snapshot.mode == 'simulation'
            yield device, bindings, send
            device.close()
            assert fake.start.await_count == 1 and fake.stop.await_count == 0
        assert fake.stop.await_count == 1


def messages(send):
    return [(entry.kwargs['action_name'].split('.')[-1], entry.kwargs.get('parameters', {}))
            for entry in send.await_args_list]


@pytest.mark.parametrize('count', [3, 5])
def test_sdk_batch_preserves_members_and_one_session(trial, count):
    device, bindings, send = trial
    intents = [transfer_intent('small',5), *[transfer_intent(f'mix{i}',150,mix=True) for i in range(count)],
               transfer_intent('last',5)]
    ops = tuple(SimpleNamespace(intent=i, bindings=bindings, description={}) for i in intents)
    prepared = device.prepare_batch('batch', ops)
    assert prepared.report['entrypoint'] == 'hamilton-python-sdk.json'
    assert not any(a.name.endswith(('.hsl', '.stp')) for a in prepared.artifacts)
    assert device.describe_batch(prepared)['member_step_ids'] == [i.step_id for i in intents]
    assert not send.await_count
    outcome = device.execute(prepared, 'trial')
    assert outcome['outcome'] == 'completed', outcome['payload']['backend']
    assert outcome['consumed_resources'] == {'small_stock':2, 'large_stock':1}
    calls = messages(send)
    assert [name for name, _ in calls] == ['tipPickup','aspirate','dispense','tipEject',
        'tipPickup','aspirate','tipEject','tipPickup','aspirate','dispense','tipEject']
    mix = calls[5][1]
    assert (mix['mixCycles'], mix['mixVolume'], mix['volumes']) == (count,150,0)
    row = outcome['payload']['backend']['pipetting']['actions'][5]
    assert [m['step_id'] for m in row['members']] == [f'mix{i}' for i in range(count)]
    assert not row['per_cycle_completion_observed']
    assert calls[4][1]['positions'][0]['labwareId'] == 'large_stock'
    assert calls[3][1]['positions'][0]['labwareId'] == 'culsma_waste'


def test_single_then_group_share_session(trial):
    device, bindings, send = trial
    prepared = device.prepare(transfer_intent('first', 5), bindings)
    assert not send.await_count
    assert device.execute(prepared, 'a')['outcome'] == 'completed'
    group = device.prepare_group('two', (transfer_intent('s2', 150), transfer_intent('s3', 5)), bindings)
    assert device.describe_group(group)['member_step_ids'] == ['s2', 's3']
    assert device.execute_group(group, 'b')['outcome'] == 'completed'
    assert [row['volumes'] for kind, row in messages(send) if kind == 'aspirate'] == [5,150,5]


@pytest.mark.parametrize('bad_reply', [TimeoutError('connection lost'),
    CommandResponse(return_status='Error', return_code=7)])
def test_stop_after_uncertain_command_preserves_only_confirmed_pickup(trial, bad_reply):
    device, bindings, send = trial
    prepared = device.prepare(transfer_intent('first', 5), bindings)
    send.side_effect = [CommandResponse(return_status='Success'), bad_reply]
    outcome = device.execute(prepared, 'a')
    assert outcome['outcome'] == 'unknown'
    assert outcome['consumed_resources'] == {'small_stock':1}
    assert [kind for kind, _ in messages(send)] == ['tipPickup','aspirate']
    with pytest.raises(MethodPreparationError):
        device.prepare(transfer_intent('second', 5), bindings)
    assert send.await_count == 2


def phases(result):
    from culsma_driver_hamilton.venus.python_sdk.plan import PythonSdkPlan
    from culsma_driver_hamilton.venus.python_sdk.channels import ChannelPhaseCommand
    return [ChannelPhaseCommand(p) for p in PythonSdkPlan.read(result.artifacts)['phases']]


def test_simultaneous_channels_send_vectors_not_eight_independent_draws(trial):
    from processing_fixture import multichannel_inputs
    device, _, send = trial
    volumes = list(range(21,29))
    result, _, _ = device.preparer.compile(*multichannel_inputs(8, volumes))
    receipts = []
    for phase in phases(result):
        phase.send(device.backend.client, receipts)
    draw, = [row for kind, row in messages(send) if kind == 'aspirate']
    assert draw['channels'] == list(range(1,9)) and draw['volumes'] == volumes
    assert [r['step_id'] for r in receipts if r['action']=='aspirate'] == [f'step{i}' for i in range(8)]


@pytest.mark.parametrize('height,channel,allowed', [(7,1,True), (.1,1,False), (123.4,1,False), (7,2,False)])
def test_unknown_level_resolves_one_probe_and_never_uses_an_invalid_response(trial, height, channel, allowed):
    from test_continuous_mixing import inputs, geometry, limits
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection
    device, _, send = trial
    g = geometry()
    record = dict(container=dict(volume_segments=g.segments, inner_radius_mm=g.wall,
                     native_floor_mm=g.native_floor, positions=['1']),
                  tip=dict(outer_radius_mm=g.tip, inlet_top_mm=g.inlet), limits=limits(), evidence='test')
    profile = SimpleNamespace(resolve=lambda *args: record)
    selector = StrokeSelection(profile, {'mix0': {'resolved_target':None}})
    result, _, _ = device.preparer.compile(*inputs(3), aspiration=selector)
    send.side_effect = lambda **kw: CommandResponse(return_status='Success', return_parameters=(
        {'channels':[{'channel':channel,'liquidLevel_mm':height}]}
        if kw['action_name'].endswith('detectLiquidLevel') else {}))
    receipts = []
    def execute():
        for phase in phases(result):
            phase.send(device.backend.client, receipts)
    if allowed:
        execute()
        assert messages(send)[2][1]['mixCycles'] == 3
    else:
        with pytest.raises(ValueError):
            execute()
    assert [kind for kind,_ in messages(send)] == ['tipPickup','detectLiquidLevel'] + (
        ['aspirate','tipEject'] if allowed else [])


@pytest.mark.parametrize('basis', ['fixed','touch_off','liquid_following'])
def test_emptying_geometry_is_kept_on_sdk_path(trial, basis):
    from test_emptying import inputs, FIXED, TOUCH
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection
    device, _, send = trial
    program, layout, execution, bindings, profiles = inputs(130, {'fixed':[FIXED], 'touch_off':[TOUCH], 'liquid_following':[]}[basis])
    selector = StrokeSelection(profiles, {'transfer_1': program['material_snapshots'][0]})
    result, _, _ = device.preparer.compile(program, layout, execution, bindings, aspiration=selector)
    for phase in phases(result):
        phase.send(device.backend.client, [])
    draw = messages(send)[1][1]
    assert draw['aspirateMode'] == 2 and draw['volumes'] == 130
    assert draw['touchOff'] == int(basis=='touch_off')
    assert draw['liquidFollowing'] == bool(draw['capacitiveLLD']) == (basis == 'liquid_following')
    assert draw['fixedHeight'] == {'fixed':.4, 'touch_off':.3, 'liquid_following':0}[basis]
    assert draw['touchOffHeight'] == (.2 if basis=='touch_off' else 0)


@pytest.mark.parametrize('strategy',['stepwise','batch'])
@pytest.mark.parametrize('with_hhs', [False, True])
def test_ordinary_culs_enters_sdk_through_os(trial, tmp_path, strategy, with_hhs):
    from culsma_os.bootstrap import OSApplicationFactory
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_os.program_manager.models import RunRequest
    device, _, send = trial
    config = dict(device.configuration, execution_strategy=strategy,
        bindings={'entry.s0::alloc':{'labware':'source','well':'1'}},
        well_positions={'target':{'A1':'1'}})
    station = SdkStation()
    if with_hhs:
        station = SdkStation(hhs_devices={'heater':17})
        config['processing'] = {'hhs':dict(labware=['target'], module_id='heater',
            loading='declared_simulation_fixture', connection_type='Vantage', device_count=1,
            device_index=1, peripherybox_node='B2')}
        send.side_effect = hhs_response
    path = tmp_path / 'os-config.json'
    path.write_text(json.dumps(config))
    program = tmp_path / 'water.culs'
    program.write_text('''let stock = tube(capacity=2000uL,load=[content(kind=ContentKind.FORMULATION,type=ContentType.BUFFER,code="WATER"):1000uL]);
let plate1 = plate(format="96well",capacity=2000uL);
let well = plate1[A1];
well << [stock:150uL];
''' + ('agit(sample=well[0],mode=shake,motion=orbital,rate=500rpm,duration=1s);' if with_hhs else '') + '''
well << [stock:5uL];
repeat 3 { well[0] << [well[0]:100uL]; }''')
    compiled = CompilationInteractor().compile([program])
    assert not [d for d in compiled.plan.diagnostics if d.severity=='error']
    factory = HamiltonPythonSdkTrialFactory(device.backend.client, station=station)
    app = OSApplicationFactory(session_factories={'hamilton-venus':factory}).build(
        HostBuildContext(tmp_path/'os.sqlite3','hamilton-venus',path,tmp_path/'artifacts',
                         station_root=tmp_path/'local'))
    try:
        app.client.start()
        run_id = app.client.submit_run(RunRequest(compiled.plan,compiled.state))
        run = app.client.get_run(run_id)
        assert run.status == 'awaiting_setup', (run.error, app.client.result(run_id))
        assert run.error is None, (run.error, [d.get('message') for d in
            (app.client.execution.host.codec.loads(run.checkpoint).get('preflight') or {}).get('diagnostics',[])])
        plan = app.client.setup_plan(run_id)
        assert send.await_count == 0
        app.client.begin_setup(run_id,plan['fingerprint'])
        app.client.confirm_setup(run_id,plan['fingerprint'],acknowledged=True,source='simulation_fixture')
        with patch('culsma_driver_hamilton.venus.python_sdk.processing.sleep'):
            app.client.run_until_settled(run_id)
        result = app.client.result(run_id)
        assert result.ok, [d.to_dict() for d in result.diagnostics]
        calls = messages(send)
        if with_hhs:
            dispenses = [i for i, (k, _) in enumerate(calls) if k == 'dispense']
            shake, = [i for i, (k, _) in enumerate(calls) if k == 'startShaker']
            assert dispenses[0] < shake < dispenses[1]
        assert [p['volumes'] for k,p in calls if k=='dispense'] == [150,5]
        assert sum(p['mixCycles'] for k,p in calls if k=='aspirate') == 3
    finally:
        app.close()


def test_sdk_trial_declares_only_implemented_operations(trial, tmp_path):
    from culsma_driver_hamilton.integrations.culsma_os.providers import HamiltonOSDeviceFactory
    from culsma_os.driver_framework.execution_mode import ExecutionSelectionInteractor, ExecutionSelection, ExecutionMode
    device, _, send = trial
    trial_factory = HamiltonPythonSdkTrialFactory(device.backend.client)
    standard = HamiltonOSDeviceFactory()
    path = tmp_path / 'station.json'
    snapshot = trial_factory.build_configuration_snapshot_reader().execute(path)
    assert snapshot.instrument_drivers == {'pipetting': ('transfer',)}
    assert snapshot.transfer_selection_capabilities == ('pipette_mix',)
    assert not snapshot.motion_capabilities and not snapshot.processing_capabilities
    existing = standard.build_configuration_snapshot_reader().execute(path)
    missing = {(device, kind) for device, kinds in existing.instrument_drivers.items()
               for kind in kinds if kind not in snapshot.instrument_drivers.get(device, ())}
    assert missing == {('centrifuge','centrifuge'), ('shaker','thermal_hold'), ('shaker','orbital_shake'),
                       ('incubator','thermal_hold'), ('magnet','magnetic_separation'),
                       ('vortexer','vortex'), ('plate_transport','labware_move')}
    selector = ExecutionSelectionInteractor()
    with pytest.raises(ValueError, match='EXECUTION_IMPLEMENTATION_UNSUPPORTED'):
        selector.select(trial_factory, ExecutionSelection(ExecutionMode.PHYSICAL))
    with pytest.raises(ValueError, match='EXECUTION_IMPLEMENTATION_UNSUPPORTED'):
        selector.select(standard, ExecutionSelection(ExecutionMode.SIMULATION, 'python_sdk'))
    assert not send.await_count


def test_new_path_cannot_run_old_artifacts_or_physical_mode(trial, tmp_path):
    from dataclasses import replace
    device, bindings, send = trial
    legacy, _, _ = mixed_device(tmp_path)
    intent = transfer_intent('first', 5)
    plan = device.prepare(intent, bindings)
    for invalid in [legacy.prepare(intent, bindings), replace(plan, mode='physical'),
                    replace(plan, intent=replace(plan.intent, step_id='different'))]:
        with pytest.raises(MethodPreparationError):
            device.backend.execute(invalid, 'attempt')
    assert not send.await_count


@pytest.mark.parametrize('kind', ['magnetic_separation','magnetic_release','labware_move','centrifuge','cytomat','hhs','vortex'])
def test_incomplete_batch_rejected_even_with_supported_first_step(trial, kind):
    from test_tip_selection import mixed_inputs
    device, _, send = trial
    compilation, layout, _ = device.preparer.compile(*mixed_inputs())
    with pytest.raises(MethodPreparationError, match=kind):
        device.backend.batch_renderer.render_batch((), ['transfer',kind], {}, layout, compilation, None)
    assert not send.await_count


def test_sdk_must_not_silently_drop_head_selection_or_mounted_travel(trial):
    from processing_fixture import multichannel_inputs
    from test_tip_selection import mixed_inputs
    device, _, send = trial
    program, layout, execution, bindings = multichannel_inputs(96)
    execution['channel']['head96'] = {'tip_models': {'HTF_L': {
        'liquid_classes': {'Water':'Water_96'}, 'volume_range_uL': [10,300]}}, 'head_change_cost':1}
    program['channel_batches']['independent_steps'] = [[t['step_id'] for t in program['transfers']]]
    result, _, _ = device.preparer.compile(program, layout, execution, bindings)
    phase = PythonSdkPlan.read(result.artifacts)['phases'][0]
    with pytest.raises(MethodPreparationError, match='tip pool'):
        device.backend.batch_renderer.bind(phase)
    mounted = mounted_plan(device)
    summary = PythonSdkPlan.summary(mounted.artifacts)
    assert summary['raised_transit_calls'] == summary['raised_retraction_calls'] == 3
    assert not send.await_count


def mounted_plan(device):
    from test_tip_selection import mixed_inputs
    result, _, _ = device.preparer.compile(*mixed_inputs(), clearances={'transfer_1': {'pipette_traverse': {
        'begin_min_tip_z_mm':290, 'end_min_tip_z_mm':300}}})
    return result


@pytest.mark.parametrize('failure', [None, 'check', 'mounted_traverse'])
def test_sdk_interleaves_registered_hsl_with_native_calls(trial, failure):
    from culsma_driver_hamilton.instruments.pipetting.traverse import MountedTravel
    device, bindings, send = trial
    device.preparer.mounted_travel = MountedTravel(230, 260, 30, 40, 10)
    op = SimpleNamespace(intent=transfer_intent('transfer_1', 100), bindings=bindings, description={})
    packet = device.prepare_batch('batch', (op,))
    calls = []

    def reply(*args, **kwargs):
        if not args:
            calls.append(kwargs['action_name'].split('.')[-1])
            return CommandResponse(return_status='Success')
        category, name, params = args
        assert (category, name) == ('Custom', 'culsma.mountedTravel')
        action = params['operation']
        calls.append(action)
        if action != 'check':
            assert params['heightTenths'] == 2700 and params['mask'] == '10000000'
        if action == 'mounted_traverse':
            assert params['labware1'] in ('source', 'target', 'culsma_waste')
        data = {} if action == failure else dict(operation=action, controller='culsma_vantage_sim_v1')
        return CommandResponse(return_status='Success', return_parameters=data)

    send.side_effect = reply
    assert not send.await_count
    outcome = device.execute(packet, 'interleave')
    if not isinstance(device.backend.client, sdk.VantageClient):
        assert outcome['outcome'] == 'rejected' and not send.await_count
    elif failure == 'check':
        assert outcome['outcome'] == 'rejected' and not outcome['consumed_resources'] and calls == ['check']
    elif failure:
        assert outcome['outcome'] == 'unknown' and outcome['consumed_resources'] == {'large_stock':1}
        assert calls == ['check', 'tipPickup', 'mounted_retract', 'mounted_traverse']
        with pytest.raises(MethodPreparationError):
            device.backend.check_ready()
    else:
        assert outcome['outcome'] == 'completed', outcome['payload']['backend']
        assert outcome['consumed_resources'] == {'large_stock':1}
        assert calls == ['check', 'tipPickup', 'mounted_retract', 'mounted_traverse',
                         'aspirate', 'mounted_retract', 'mounted_traverse', 'dispense',
                         'mounted_retract', 'mounted_traverse', 'tipEject']
        rows = outcome['payload']['backend']['pipetting']['actions']
        assert [r['phase_index'] for r in rows] == list(range(10))
        assert all(r['status']=='returned' for r in rows)



@pytest.mark.parametrize('operation, suffix', [
    ('env_hold', 'with env(thermal=37C,duration=3s){hold(sample=well[0]);}'),
    ('agit', 'agit(sample=well[0],mode=shake,motion=orbital,rate=500rpm,duration=1s);'),
    ('agit', 'agit(sample=well[0],mode=vortex,duration=3s);'),
    ('agit', 'agit(sample=well[0],mode=centrifuge,drive=400g,duration=3s);'),
    ('sep', 'with env(duration=3s){sep(sample=well[0],program=centrifuge_program(drive=400g));}'),
    ('sep', 'with env(field=magnetic_rack){hold(well);sep(sample=well,program=magnetic_program(duration=3s),component_fates={WATER:{bound:0%,flowthrough:100%}});}'),
    ('frac', 'with env(duration=3s){frac(sample=well[0],program=density_gradient_program('
             'axis=DensityGradientAxis.DENSITY,order=DensityGradientOrder.TOP_TO_BOTTOM,bins=3,drive=400g));}'),
])
def test_unbound_language_operations_stop_before_dispatch(trial, tmp_path, operation, suffix):
    from culsma_os.bootstrap import OSApplicationFactory
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_os.program_manager.models import RunRequest
    device, _, send = trial
    path = tmp_path / 'os-config.json'
    path.write_text(json.dumps(dict(device.configuration, execution_strategy='batch',
        bindings={'entry.s0::alloc':{'labware':'source','well':'1'}},
        well_positions={'target':{'A1':'1'}})))
    program = tmp_path / 'unsupported.culs'
    program.write_text('''let stock = tube(capacity=2000uL,load=[content(kind=ContentKind.FORMULATION,type=ContentType.BUFFER,code="WATER"):1000uL]);
let plate1 = plate(format="96well",capacity=2000uL);
let well = plate1[A1];
well << [stock:150uL];
''' + suffix)
    compiled = CompilationInteractor().compile([program])
    assert not [d for obj in (compiled.semantic, compiled.typed, compiled.plan)
                for d in obj.diagnostics if d.severity == 'error']
    assert operation in {s.op for p in compiled.plan.plans for s in p.steps}
    factory = HamiltonPythonSdkTrialFactory(device.backend.client)
    app = OSApplicationFactory(session_factories={'hamilton-venus':factory}).build(
        HostBuildContext(tmp_path/'os.sqlite3','hamilton-venus',path,tmp_path/'artifacts',
                         station_root=tmp_path/'local'))
    try:
        app.client.start()
        run_id = app.client.submit_run(RunRequest(compiled.plan,compiled.state))
        run = app.client.get_run(run_id)
        checkpoint = app.client.execution.host.codec.loads(run.checkpoint)
        diagnostics = (checkpoint.get('preflight') or {}).get('diagnostics',[])
        assert run.error == 'SETUP_PREFLIGHT_REJECTED'
        assert any(d['code'] == 'PREFLIGHT_OPERATION_REJECTED' and
                   'INSTRUMENT_DRIVER_UNAVAILABLE' in d['message'] for d in diagnostics), diagnostics
        assert not send.await_count
    finally:
        app.close()


def test_missing_late_client_call_rejected_during_prepare(trial):
    device, bindings, send = trial
    with patch.object(device.backend.client, 'tip_eject', None):
        with pytest.raises(MethodPreparationError, match='tip_eject'):
            device.prepare(transfer_intent('first', 5), bindings)
    assert not send.await_count


def test_additional_command_owner_does_not_change_the_other_binding(trial):
    from culsma_driver_hamilton.venus.python_sdk.backend import PythonSdkBindings
    from culsma_driver_hamilton.venus.python_sdk.channels import ChannelPhaseCommand

    class TestReader:
        operation_kinds = ('test_read',)
        instrument_drivers = {'test_reader': ('test_read',)}
        kinds = ('read',)
        evidence_key = 'test_reader'
        required_methods = ('read',)
        planned_pickups = 0

        def __init__(self, phase):
            self.phase = phase

        @staticmethod
        def project_block(block, context):
            return [[dict(kind='read', step_id=o.intent.step_id)] for o, _ in block]

        def send(self, client, receipts):
            receipts.append(client.read(self.phase))
            return 0

    registry = PythonSdkBindings((ChannelPhaseCommand, TestReader))
    assert registry.instrument_drivers == {'pipetting': ('transfer',), 'test_reader': ('test_read',)}
    phase = [{'kind':'read', 'step_id':'s1'}]
    from test_tip_selection import mixed_inputs
    compilation, layout, _ = trial[0].preparer.compile(*mixed_inputs())
    ids = PythonSdkPlan.read(compilation.artifacts)['steps']
    ops = [SimpleNamespace(intent=SimpleNamespace(step_id=i)) for i in [*ids, 's1']]
    artifacts, _, _ = registry.render_batch(ops, ['transfer'] * len(ids) + ['test_read'],
                                            {}, layout, compilation, None)
    assert PythonSdkPlan.read(artifacts)['phases'][-1] == phase
    evidence = []
    assert registry.bind(phase).send(SimpleNamespace(read=lambda p: p[0]['step_id']), evidence) == 0
    assert evidence == ['s1']
    with pytest.raises(MethodPreparationError, match='Duplicate'):
        PythonSdkBindings((TestReader, TestReader))


@pytest.mark.parametrize('size', [16, 96])
def test_sdk_head96_dispatch(trial, size):
    from processing_fixture import multichannel_inputs
    device, _, send = trial
    program, layout, execution, bindings = multichannel_inputs(size)
    positions = tuple(execution['tips']['available_positions'])
    policy = dict(liquid_classes={'Water':'Water_96'}, volume_range_uL=[10,300],
                  prepared_tip_supports={'tips': list(positions)})
    execution['channel']['head96'] = dict(tip_models={'HTF_L': policy}, head_change_cost=1)
    program['channel_batches']['independent_steps'] = [[t['step_id'] for t in program['transfers']]]
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from culsma_driver_hamilton.operations import ResolvedContainerRef, TransferAliquot, TransferIntent
    session = PythonSdkBackend(device.backend.client, station=SdkStation(tip_pools={'tips':'pool'}))
    config = dict(device.configuration, layout=layout, execution=execution, execution_strategy='batch')
    driver = HamiltonDeviceExecutionInteractor(device.preparer, config, session)
    locations_by_id = {b['container_id']: SimpleNamespace(reference=ResolvedContainerRef(b['container_id']),
        allocation_step_id=b['allocation_id'], labware=b['labware'], well=b['position'], capacity_uL=2000,
        carrier_position=None) for b in bindings}
    ops = tuple(SimpleNamespace(intent=TransferIntent(f'step{i}', locations_by_id[f'target{i}'].reference,
                (TransferAliquot(locations_by_id[f'source{i}'].reference, 50),)),
                description={'channel_batches':program['channel_batches']},
                bindings=tuple(locations_by_id.values())) for i in range(size))
    prepared = driver.prepare_batch('batch', ops)
    assert prepared.tip_count == size and prepared.report['channel_execution']['head96_calls'] == 4
    assert not send.await_count
    def reply(**request):
        values = {}
        if request['action_name'] == 'tipPool.getAvailableTips':
            values = dict(totalAvailableTips=size, availableTips=[{'tips':dict(count=size, positions=locations)}])
        return CommandResponse(return_status='Success', return_parameters=values)
    locations = positions[::-1]
    send.side_effect = reply
    mismatch = driver.execute(prepared, 'bad')
    assert mismatch['outcome'] == 'rejected' and not mismatch['consumed_resources']
    assert driver.next_tip_index == 0
    assert [n for n, _ in messages(send)] == ['getAvailableTips']
    locations = positions
    send.reset_mock()
    prepared = driver.prepare_batch('retry', ops)
    outcome = driver.execute(prepared, 'trial')
    assert outcome['outcome'] == 'completed', outcome
    assert outcome['consumed_resources'] == {'tips':size} and driver.next_tip_index == size
    check, *calls = messages(send)
    assert check == ('getAvailableTips', {'tipPool':'pool'})
    assert calls[1][1]['mphSelection'] == list(positions)
    assert calls[2][1]['mphSelection'] == list(positions)
    if size == 16:
        assert calls[0][1]['count'] == 2 and calls[0][1]['mphPickupSide'] == 0
    assert [name for name, _ in calls] == ['tipPickup' if size == 96 else 'tipPickupPartial',
                                            'aspirate', 'dispense', 'tipEject']
    assert calls[0][1]['tipPool'] == 'pool'
    assert calls[1][1]['liquidClass'] == 'Water_96'
    assert len(outcome['payload']['backend']['pipetting']['actions']) == 4 * size


def sdk_processing(trial, tmp_path, module, station_bindings):
    from test_processing_load_sequence import station
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from culsma_driver_hamilton.venus.python_sdk import build_sdk_bundle
    base, _, bindings = station(tmp_path, module)
    config = dict(base.configuration, execution_strategy='batch')
    bundle = build_sdk_bundle()
    bundle.layout = base.preparer.layout
    backend = PythonSdkBackend(trial[0].backend.client, station=station_bindings)
    if module == 'magnet':
        from processing_fixture import SyntheticLabwareRepository
        from culsma_driver_hamilton.repositories.labware import BundledHamiltonLabwareRepository
        class Geometry(SyntheticLabwareRepository):
            def read(self, path):
                if path == r'Alpaqua\Alpaqua_MagEx.tml':
                    return BundledHamiltonLabwareRepository().read(path)
                return super().read(path)
        bundle.layout.layout.repository = Geometry(bundle.layout.layout.archive)
        config['layout']['carriers']['plates'] = {'model':'CAR_HHS_3DWP', 'track':'29'}
        for name in ('batch_A', 'batch_B'):
            config['layout']['labware'][name]['model'] = 'ABg_96_VB_DWP_2200ul'
        config['processing']['magnet'].update(execution='venus_simulation', placement={'carrier':'plates', 'site':'3'})
        config['well_positions'] = {name: {'A1':'A1'} for name in ('batch_A','batch_B')}
    return HamiltonDeviceExecutionInteractor(bundle, config, backend), bindings, trial[2]


def hhs_response(**request):
    values = {}
    if request['action_name'] == 'HHS.getDeviceIds':
        values = dict(deviceIds=[dict(deviceId=17),dict(deviceId=19)])
    if request['action_name'] == 'HHS.setPlateLock':
        values = dict(plateLockStatus=request['parameters']['lock'])
    return CommandResponse(return_status='Success', return_parameters=values)


def test_sdk_hhs_batch(trial, tmp_path):
    from culsma_driver_hamilton.processing_models import HamiltonOrbitalShakeIntent, HamiltonThermalHoldIntent
    device, bindings, send = sdk_processing(trial, tmp_path, 'hhs', SdkStation(hhs_devices={'heater':17}))
    targets = (bindings[0].reference,)
    send.side_effect = hhs_response
    intents = [HamiltonOrbitalShakeIntent('shake', targets, 500, 2, 30),
               HamiltonThermalHoldIntent('hold', targets, 28, 4)]
    ops = tuple(SimpleNamespace(intent=i, bindings=bindings, description={}) for i in intents)
    prepared = device.prepare_batch('batch', ops)
    assert not send.await_count
    with patch('culsma_driver_hamilton.venus.python_sdk.processing.sleep') as wait:
        outcome = device.execute(prepared, 'trial')
    assert outcome['outcome'] == 'completed', outcome['payload']['backend']
    assert [c.args for c in wait.call_args_list] == [(2,), (4,)]
    check, *calls = messages(send)
    assert check[0] == 'getDeviceIds'
    assert all(row['deviceId'] == 17 for _, row in calls)
    assert [row['speed'] for name, row in calls if name == 'startShaker'] == [500]
    assert [row['temperature'] for name, row in calls if name == 'startTempControl'] == [30, 28]


@pytest.mark.parametrize('method', ['iswap_transport', 'core_transport'])
@pytest.mark.parametrize('confirm', [True, False])
def test_sdk_magnet_batch(trial, tmp_path, method, confirm):
    from dataclasses import dataclass
    from culsma_os.device_manager.instruments.execution_models import MagneticSeparationIntent, MagneticReleaseIntent
    from culsma_driver_hamilton.operations import TransferIntent, TransferAliquot
    @dataclass(frozen=True)
    class Routed(TransferIntent):
        producer_step_id: str = ''
    device, bindings, send = sdk_processing(trial, tmp_path, 'magnet',
        SdkStation(grips={'batch_A':PlateGrip(method, 4.0)}))
    last = {}
    def reply(**request):
        values = {}
        if request['action_name'].endswith('moveLabware'):
            last.update({key:request['parameters'][key] for key in ('carrier','site')})
        if request['action_name'] == 'status.getLabwareLocation' and confirm:
            values = last
        return CommandResponse(return_status='Success', return_parameters=values)
    send.side_effect = reply
    source, dest = (b.reference for b in bindings)
    hold = MagneticSeparationIntent('hold', (source,), 2)
    draw = Routed('draw', dest, (TransferAliquot(source, 10),), producer_step_id='hold')
    release = MagneticReleaseIntent('release', (source,), 'hold')
    ops = tuple(SimpleNamespace(intent=i, bindings=bindings, description={}) for i in (hold, draw, release))
    prepared = device.prepare_batch('batch', ops)
    assert not send.await_count
    with patch('culsma_driver_hamilton.venus.python_sdk.processing.sleep') as wait:
        outcome = device.execute(prepared, 'trial')
    if not confirm:
        assert outcome['outcome'] == 'unknown'
        assert [k for k, _ in messages(send)] == ['moveLabware','getLabwareLocation']
        assert not outcome['consumed_resources']
        wait.assert_not_called()
        return
    assert outcome['outcome'] == 'completed', outcome['payload']['backend']
    wait.assert_called_once_with(2)
    calls = [(k,v) for k,v in messages(send) if k != 'getLabwareLocation']
    assert [name for name, _ in calls[1:-1]] == ['tipPickup','aspirate','dispense','tipEject']
    backend = outcome['payload']['backend']
    sequence = sorted((r['phase_index'],r['step_id']) for bucket in ('magnet','plate_transport','pipetting')
                      for r in backend[bucket]['actions'])
    assert [s for _,s in sequence] == ['hold','hold', *(['draw']*4), 'release']
    assert calls[0][1]['carrier'] == 'culsma_passive_magnet'
    assert calls[-1][1]['carrier'] == 'plates' and calls[-1][1]['site'] == '1'
    assert calls[2][1]['positions'][0]['labwareId'] == 'batch_A'


def test_sdk_parallel_heated_wave(trial, tmp_path):
    from test_hhs_pool import pool_station
    from test_hhs_parallel import operations_for
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from culsma_driver_hamilton.venus.python_sdk import build_sdk_bundle
    base, _, bindings = pool_station(tmp_path, 2, 2)
    bundle = build_sdk_bundle()
    bundle.layout = base.preparer.layout
    backend = PythonSdkBackend(trial[0].backend.client,
                               station=SdkStation(hhs_devices={'hhs_0':17,'hhs_1':19}))
    device = HamiltonDeviceExecutionInteractor(bundle, base.configuration, backend)
    prepared = device.prepare_batch('batch', operations_for(bindings, 2, action='heated_shake'))
    send = trial[2]
    send.side_effect = hhs_response
    with patch('culsma_driver_hamilton.venus.python_sdk.processing.sleep') as wait:
        outcome = device.execute(prepared, 'trial')
    assert outcome['outcome'] == 'completed', outcome['payload']['backend']
    wait.assert_called_once_with(10)
    calls = messages(send)
    assert [row['deviceId'] for k,row in calls if k=='startShaker'] == [17,19]
    assert [k for k,_ in calls if k in ('startShaker','waitForTempControl')] == [
        'waitForTempControl', 'waitForTempControl','startShaker','startShaker']
    # Match the HSL group barrier. Both devices must stop before either unlocks.
    assert [(kind, args['deviceId']) for kind, args in calls[-6:]] == [
        ('stopShaker', 17), ('stopTempControl', 17), ('stopShaker', 19), ('stopTempControl', 19),
        ('setPlateLock', 17), ('setPlateLock', 19)]
    assert all(not args['lock'] for _, args in calls[-2:])


def test_sdk_staging_counts_new_tips_once_and_rejects_unverified_descent(trial):
    from test_head_timing_and_staging import staging_input
    result, _, _ = trial[0].preparer.compile(*staging_input())
    summary = PythonSdkPlan.summary(result.artifacts)
    assert summary['tips_picked'] == 16 and summary['channel_actions']['tip_pickup'] == 32
    backend = PythonSdkBackend(trial[0].backend.client,
        station=SdkStation(tip_pools={'support': 'pool'}))
    plan = PythonSdkPlan.read(result.artifacts)
    prepared = SimpleNamespace(mode='simulation', intent=SimpleNamespace(member_step_ids=plan['steps']),
        report={'entrypoint':result.entrypoint}, artifacts=result.artifacts, tip_count=16)
    with pytest.raises(MethodPreparationError, match='whole-head descent'):
        backend.validate(prepared)
    assert not trial[2].await_count


@pytest.mark.parametrize('bad', ['device','lock'])
def test_sdk_single_hhs_requires_device_and_lock_receipts(trial, tmp_path, bad):
    from culsma_driver_hamilton.processing_models import HamiltonOrbitalShakeIntent
    device, bindings, send = sdk_processing(trial, tmp_path, 'hhs', SdkStation(hhs_devices={'heater':17}))
    intent = HamiltonOrbitalShakeIntent('shake', (bindings[0].reference,), 500, 2)
    prepared = device.prepare_processing(intent, bindings)
    def reply(**request):
        if request['action_name'] == ('HHS.setPlateLock' if bad == 'lock' else 'HHS.getDeviceIds'):
            return CommandResponse(return_status='Success')
        return hhs_response(**request)
    send.side_effect = reply
    result = device.execute(prepared, 'trial')
    assert result['outcome'] == ('unknown' if bad == 'lock' else 'rejected')
    assert messages(send)[-1][0] == ('setPlateLock' if bad == 'lock' else 'getDeviceIds')
    assert all(name != 'startShaker' for name,_ in messages(send))


def test_sdk_combined_culs_keeps_processing_order(trial, tmp_path):
    from copy import deepcopy
    from culsma_os.bootstrap import OSApplicationFactory
    from culsma_os.program_manager.interactors.compilation import CompilationInteractor
    from culsma_os.program_manager.models import RunRequest
    device, _, send = trial
    config = deepcopy(device.configuration)
    config.update(execution_strategy='batch', bindings={'entry.s0::alloc':{'labware':'source','well':'1'}},
                  well_positions={'target':{'A1':'A1'}})
    config['layout']['carriers']['plates'] = {'model':'CAR_HHS_3DWP','track':'29'}
    config['layout']['labware']['target']['model'] = 'ABg_96_VB_DWP_2200ul'
    config['processing'] = {
        'hhs':dict(labware=['target'],module_id='heater',loading='declared_simulation_fixture',
                   connection_type='Vantage',device_count=1,device_index=1,peripherybox_node='B2'),
        'magnet':dict(labware=['target'],module_id='rack',kind='passive_rack',
                      execution='venus_simulation',placement={'carrier':'plates','site':'3'})}
    path = tmp_path / 'os-config.json'
    path.write_text(json.dumps(config))
    program = tmp_path / 'sequence.culs'
    program.write_text('''let stock = tube(capacity=2000uL,load=[content(kind=ContentKind.FORMULATION,type=ContentType.BUFFER,code="WATER"):1000uL]);
let plate1 = plate(format="96well",capacity=2000uL);
let well = plate1[A1];
well << [stock:150uL];
agit(sample=well[0],mode=shake,motion=orbital,rate=500rpm,duration=1s);
with env(field=magnetic_rack){hold(well);sep(sample=well,program=magnetic_program(duration=3s),component_fates={WATER:{bound:0%,flowthrough:100%}});}
''')
    compiled = CompilationInteractor().compile([program])
    assert not [d for d in compiled.plan.diagnostics if d.severity=='error']
    factory = HamiltonPythonSdkTrialFactory(device.backend.client, station=SdkStation(
        hhs_devices={'heater':17}, grips={'target':PlateGrip('iswap_transport',4)}))
    app = OSApplicationFactory(session_factories={'hamilton-venus':factory}).build(
        HostBuildContext(tmp_path/'os.sqlite3','hamilton-venus',path,tmp_path/'artifacts',
                         station_root=tmp_path/'local'))
    last = {}
    def reply(**request):
        if request['action_name'].endswith('moveLabware'):
            last.update({key:request['parameters'][key] for key in ('carrier','site')})
        if request['action_name'] == 'status.getLabwareLocation':
            return CommandResponse(return_status='Success',return_parameters=last)
        return hhs_response(**request)
    send.side_effect = reply
    try:
        app.client.start()
        run_id = app.client.submit_run(RunRequest(compiled.plan,compiled.state))
        run = app.client.get_run(run_id)
        assert run.error is None, (run.error, [d.get('message') for d in
            (app.client.execution.host.codec.loads(run.checkpoint).get('preflight') or {}).get('diagnostics',[])])
        plan = app.client.setup_plan(run_id)
        assert send.await_count == 0
        app.client.begin_setup(run_id,plan['fingerprint'])
        app.client.confirm_setup(run_id,plan['fingerprint'],acknowledged=True,source='simulation_fixture')
        with patch('culsma_driver_hamilton.venus.python_sdk.processing.sleep') as wait:
            app.client.run_until_settled(run_id)
        result = app.client.result(run_id)
        assert result.ok, [d.to_dict() for d in result.diagnostics]
        assert [c.args for c in wait.call_args_list] == [(1,), (3,)]
        assert [k for k,_ in messages(send) if k in ('dispense','startShaker','moveLabware')] == [
            'dispense','startShaker','moveLabware','moveLabware']
    finally:
        app.close()


def test_sdk_snapshot_only_reports_bound_processing_modules(trial, tmp_path):
    device, _, _ = sdk_processing(trial, tmp_path, 'magnet', SdkStation())
    configuration = device.configuration
    factory = HamiltonPythonSdkTrialFactory(trial[0].backend.client,
        station=SdkStation(grips={'batch_A':PlateGrip('iswap_transport',4)}))
    reader = factory.build_configuration_snapshot_reader()
    from culsma_driver_hamilton.assembly import build_configuration_profile
    snapshot = reader.describe(configuration, build_configuration_profile())
    assert snapshot.processing_capabilities['magnetic_separation']['magnet']['labware'] == ['batch_A']
    assert not snapshot.motion_capabilities
    assert not trial[2].await_count


@pytest.mark.parametrize('stock,surface,following', [
    (155, None, False), (300, None, True),
    (155, 5.1, False), (155, 6, True), (300, 12, True), (300, 5.1, False)])
def test_sdk_aspiration_follows_source_eligibility(trial, stock, surface, following):
    live = surface is not None
    from test_emptying import inputs
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection
    device, _, send = trial
    program, layout, execution, bindings, profiles = inputs(stock)
    expected = 'hamilton' if following else 'culsma'
    snapshot = dict(program['material_snapshots'][0])
    if live:
        snapshot['resolved_source'] = None
    selection = StrokeSelection(profiles, {'transfer_1':snapshot})
    result, _, _ = device.preparer.compile(program, layout, execution, bindings, aspiration=selection)
    report = result.report_values()['pipetting_strategies']['steps'][0]['aspiration'][0]
    assert report['selection'] == ('after_detection' if live else expected)
    send.side_effect = lambda **kw: CommandResponse(return_status='Success', return_parameters=(
        {'channels':[{'channel':1,'liquidLevel_mm':surface}]} if kw['action_name'].endswith('detectLiquidLevel') else {}))
    receipts = []
    for phase in phases(result):
        phase.send(device.backend.client, receipts)
    calls = messages(send)
    assert sum(k == 'detectLiquidLevel' for k,_ in calls) == int(live)
    draw, = [v for k,v in calls if k=='aspirate']
    assert draw['volumes'] == 130
    assert draw['liquidFollowing'] == following
    if live:
        probe, = [r for r in receipts if r['action']=='detect_liquid_level']
        assert probe['aspiration_strategy']['selection'] == expected


@pytest.mark.parametrize('stop_error', [False, True])
def test_sdk_hhs_interrupt_does_not_leave_started_actions_unaccounted(trial, tmp_path, stop_error):
    from culsma_driver_hamilton.processing_models import HamiltonOrbitalShakeIntent
    device, bindings, send = sdk_processing(trial, tmp_path, 'hhs', SdkStation(hhs_devices={'heater':17}))
    intent = HamiltonOrbitalShakeIntent('shake', (bindings[0].reference,), 500, 2, 30)
    prepared = device.prepare_processing(intent, bindings)

    def reply(**request):
        if (stop_error and request['action_name'] == 'HHS.stopShaker'
                and any(k == 'startShaker' for k, _ in messages(send))):
            raise TimeoutError('missing stop receipt')
        return hhs_response(**request)

    send.side_effect = reply
    with patch('culsma_driver_hamilton.venus.python_sdk.processing.sleep', side_effect=TimeoutError('wait')):
        result = device.execute(prepared, 'trial')
    assert result['outcome'] == 'unknown'
    assert [k for k, _ in messages(send)][-3:] == ['startShaker', 'stopShaker', 'stopTempControl']
    evidence = result['payload']['backend']
    assert evidence['detail'] == 'wait'
    assert [c['status'] for c in evidence['cleanup']] == ['unknown' if stop_error else 'returned', 'returned']
    assert all(c['arguments'] == {'device_id': 17} for c in evidence['cleanup'])


def test_mounted_parallel_phase_shares_clearance_and_preserves_destinations():
    from processing_fixture import multichannel_inputs
    from culsma_driver_hamilton.venus.python_sdk import build_sdk_bundle
    from culsma_driver_hamilton.venus.python_sdk.mounted import MountedTravelCommand
    result, _, _ = build_sdk_bundle().compile(*multichannel_inputs(8),
        clearances={'step0': {'pipette_traverse': {'begin_min_tip_z_mm': 260.2, 'end_min_tip_z_mm': 265}}})
    phases = PythonSdkPlan.read(result.artifacts)['phases']
    index = next(i for i, p in enumerate(phases) if p[0]['kind'] == 'aspirate')
    draw = phases[index]
    assert len(draw) == 8
    move = MountedTravelCommand(phases[index-1])
    assert move.kind == 'mounted_traverse'
    assert move.params['mask'] == '11111111' and move.params['heightTenths'] == 2650
    for lane in draw:
        n = lane['channel']
        assert move.params[f'labware{n}'] == lane['position']['labwareId']
        assert move.params[f'well{n}'] == lane['position']['wellId']
    assert phases[index+1][0]['kind'] == 'mounted_retract'
