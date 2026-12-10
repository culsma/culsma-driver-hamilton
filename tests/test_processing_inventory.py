"""Use unrelated inventory names through actual preparation and local execution."""
from copy import deepcopy
from dataclasses import replace, dataclass
from hashlib import sha256
import json
from types import SimpleNamespace
import pytest

from test_processing_load_sequence import station
from culsma_driver_hamilton.instruments.incubator.tubes import HamiltonCytomatTubeInteractor, HamiltonCytomatTubeConfigurationInteractor
from culsma_driver_hamilton.instruments.heater_shaker.tube_vortex import HamiltonTubeVortexInteractor, HamiltonTubeVortexConfigurationInteractor
from culsma_driver_hamilton.interactors.simulation_loading_interactor import HamiltonSimulationLoadingInteractor
from culsma_driver_hamilton.instruments.incubator.exchange import HamiltonCytomatExchangeMethodInteractor, INSTANCE_EXCHANGE_PROFILE
from culsma_driver_hamilton.instruments.magnet.interactors import HamiltonMagneticInteractor
from culsma_driver_hamilton.processing_models import HamiltonThermalHoldIntent, HamiltonVortexIntent, HamiltonMagneticIntent
from culsma_driver_hamilton.operations import ResolvedContainerRef
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.simulation.interactors import HamiltonLocalSimulationInteractor
from culsma_driver_hamilton.simulation.models import SimulationBundleRequest
from culsma_driver_hamilton.simulation.repository import FileHamiltonSimulationRepository


@pytest.mark.parametrize('kind', ['cytomat_tubes', 'hhs_vortex'])
def test_two_tube_racks_share_one_instrument(tmp_path, kind):
    device, original, bindings = station(tmp_path, 'magnet')
    config = deepcopy(device.configuration)
    model = 'SMP_CAR_32_EPIL_A01_2.0mLTubes.rck'
    rows = [{'id': name, 'model': model, 'parent': 'default', 'site': str(i), 'origin_mm': [0,0,0],
             'angle_deg': 0, 'category': 'labware'} for i, name in enumerate(('batch_A', 'batch_B'))]
    config['layout'] = {'schema': 'hamilton_layout_instances_v1', 'layout': {'objects': rows}}
    settings = {'module_id': 'tubes', 'labware_models': [model]}
    settings.update({'holder_positions': [['1']]} if kind == 'cytomat_tubes' else {'positions': ['1'], 'default_rate_rpm': 500})
    config['processing'] = {kind: settings}
    raw = json.loads((tmp_path / 'loadout.json').read_text())
    loading = HamiltonSimulationLoadingInteractor()
    loading.configure_peripherals(raw, config)
    loading.configure_tube_incubator(raw, config)
    loading.configure_tube_vortex(raw, config)
    path = tmp_path / 'tubes.json'; path.write_text(json.dumps(raw))
    backend = HamiltonLocalSimulationInteractor(FileHamiltonSimulationRepository(tmp_path / 'tubes'), path)
    backend.supports_local_hhs_vortex = True
    owner = (HamiltonCytomatTubeInteractor if kind == 'cytomat_tubes' else HamiltonTubeVortexInteractor)(config, 'r1', backend)
    rules = HamiltonCytomatTubeConfigurationInteractor() if kind == 'cytomat_tubes' else HamiltonTubeVortexConfigurationInteractor()
    cap = next(iter(next(iter(rules.capabilities(config).values())).values()))
    assert cap['labware'] == ['batch_A', 'batch_B']
    bindings = [SimpleNamespace(**{**vars(b), 'well': '1'}) for b in bindings]
    for name in ('batch_B', 'batch_A'):
        targets = (ResolvedContainerRef(name),)
        intent = HamiltonThermalHoldIntent(name, targets, 37, 2) if kind == 'cytomat_tubes' else HamiltonVortexIntent(name, targets, 500, 2)
        prepared = owner.prepare(intent, bindings)
        assert json.loads(prepared.artifacts[0].content)['labware'] == name
        outcome = backend.execute(prepared, name)
        assert outcome.outcome == 'completed', outcome.evidence
    assert float(backend.snapshot()['state']['virtual_time_seconds']) == 4


def test_stepwise_release_uses_durable_producer_load(tmp_path):
    device, backend, bindings = station(tmp_path, 'magnet')
    owner = device.magnetic
    targets = (ResolvedContainerRef('batch_B'),)
    hold = owner.prepare(HamiltonMagneticIntent('hold', targets, 2, None), bindings)
    assert backend.execute(hold, 'hold').outcome == 'completed'
    # Reconstruct the driver to exercise persisted state, not an in-memory guess.
    owner = HamiltonMagneticInteractor(device.configuration, device.revision, backend)
    release = HamiltonMagneticIntent('release', targets, 0, 'hold')
    assert owner.operation_plate(release, ()) == 'batch_B'
    with pytest.raises(MethodPreparationError):
        owner.operation_plate(replace(release, producer_step_id='another'), ())
    assert backend.execute(owner.prepare(release, ()), 'release').outcome == 'completed'
    assert backend.snapshot()['state']['plate_locations']['batch_B'] == 'deck:batch_B'


def native_cytomat_fixture(tmp_path):
    device, original, _ = station(tmp_path, 'cytomat')
    config = deepcopy(device.configuration)
    for name in ('batch_A', 'batch_B'):
        config['layout']['labware'][name]['model'] = 'ABg_96_VB_DWP_2200ul'
    config['layout']['carriers']['plates'] = {'model': 'CAR_HHS_3DWP', 'track': '29'}
    config['layout']['labware']['DWP96_CY'] = {'model': 'ABg_96_VB_DWP_2200ul', 'carrier': 'plates', 'site': '3'}
    layout = device.preparer.layout.execute(config['layout'], config['execution']['waste'])
    content = next(a.content for a in layout.artifacts if a.name == 'layout_generated.lay')
    raw = json.loads((tmp_path / 'loadout.json').read_text())
    raw['profile']['cytomat']['profile_id'] = INSTANCE_EXCHANGE_PROFILE
    path = tmp_path / 'native.json'; path.write_text(json.dumps(raw))
    backend = HamiltonLocalSimulationInteractor(FileHamiltonSimulationRepository(tmp_path / 'native'), path)
    return backend, content


def test_native_cytomat_accepts_each_home_and_configured_slot(tmp_path):
    backend, content = native_cytomat_fixture(tmp_path)
    for name in ('batch_B', 'batch_A'):
        files, _ = HamiltonCytomatExchangeMethodInteractor().prepare(content, 37, 2,
            {'co2_percent':5, 'o2_percent':20, 'humidity_percent':90}, INSTANCE_EXCHANGE_PROFILE,
            name, port=7, stacker=2, level=3)
        artifacts = tuple(MethodArtifact(n, 'application/octet-stream', b, sha256(b).hexdigest()) for n,b in files.items())
        request = SimulationBundleRequest(artifacts, {'entrypoint': 'cytomat_exchange_generated.hsl'})
        outcome = backend.execute(request, name)
        assert outcome.outcome == 'completed', outcome.evidence
        events = outcome.evidence['action_results']
        assert next(e for e in events if e['kind'] == 'cytomat_store')['location'] == '2:3'
        assert {e['labware'] for e in events if 'labware' in e} == {name}
    assert backend.snapshot()['state']['plate_locations'] == {'batch_A':'deck:batch_A', 'batch_B':'deck:batch_B'}


def test_native_magnet_methods_route_both_loads_and_supernatant(tmp_path):
    from processing_fixture import SyntheticLabwareRepository
    from culsma_driver_hamilton.repositories.labware import BundledHamiltonLabwareRepository
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from culsma_driver_hamilton.instruments.magnet.method import HamiltonPassiveMagnetMethodInteractor
    from culsma_driver_hamilton.operations import TransferIntent, TransferAliquot

    device, _, bindings = station(tmp_path, 'magnet')
    config = deepcopy(device.configuration)
    config['execution_strategy'] = 'batch'
    config['layout']['carriers']['plates'] = {'model':'CAR_HHS_3DWP', 'track':'29'}
    for name in ('batch_A', 'batch_B'):
        config['layout']['labware'][name]['model'] = 'ABg_96_VB_DWP_2200ul'
    config['processing']['magnet'].update(execution='venus_simulation', placement={'carrier':'plates', 'site':'3'})
    config['well_positions'] = {name: {'A1':'A1'} for name in ('batch_A','batch_B')}
    class Geometry(SyntheticLabwareRepository):
        def read(self, path):
            if path == r'Alpaqua\Alpaqua_MagEx.tml':
                return BundledHamiltonLabwareRepository().read(path)
            return super().read(path)
    device.preparer.layout.layout.repository = Geometry(device.preparer.layout.layout.archive)
    backend = SimpleNamespace(supports_native_magnetic=True, validate=lambda plan: None)
    device = HamiltonDeviceExecutionInteractor(device.preparer, config, backend)
    from culsma_os.device_manager.instruments.execution_models import MagneticSeparationIntent, MagneticReleaseIntent
    @dataclass(frozen=True)
    class MagneticTransfer(TransferIntent):
        producer_step_id: str = ''
    operations = []
    for name, dest in (('batch_B', 'batch_A'), ('batch_A', 'batch_B')):
        target = ResolvedContainerRef(name)
        hold = MagneticSeparationIntent('hold_' + name, (target,), 2)
        transfer = MagneticTransfer('transfer_' + name, ResolvedContainerRef(dest), (TransferAliquot(target, 10),), producer_step_id=hold.step_id)
        release = MagneticReleaseIntent('release_' + name, (target,), hold.step_id)
        operations.extend(SimpleNamespace(intent=i, bindings=bindings, description={}) for i in (hold, transfer, release))
    method = HamiltonPassiveMagnetMethodInteractor(device)
    kinds, _ = method.validate_operations('batch', tuple(operations))
    assert method.operation_plates(operations, kinds)['transfer_batch_B'] == 'batch_B'
    for prepared in (device.execution_batches.prepare('batch', tuple(operations)), method.prepare('direct', tuple(operations), 'plates', '3')):
        hsl = next(a.content.decode() for a in prepared.artifacts if a.name == prepared.report['entrypoint'])
        # Both dispatch paths must bound the native main statement list.
        # Magnetic-only methods previously bypassed the general batch fix.
        main = hsl.split('method main() void {', 1)[1]
        assert 'STEP_BEGIN' not in main
        assert 'Channel_Aspirate' not in main
        assert all(main.count(f'ExecuteStep{i}();') == 1 for i in range(len(operations)))
        from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor
        decoder = HamiltonMethodDecodeInteractor()
        expanded = decoder.expand_step_functions(decoder.source(next(
            a.content for a in prepared.artifacts if a.name == prepared.report['entrypoint'])))
        begins = [line for _, line in expanded if '[CULSMA_BATCH] STEP_BEGIN ' in line]
        assert len(begins) == len(operations)
        assert begins == [f'Trace("[CULSMA_BATCH] STEP_BEGIN {step}");' for step in (
            'hold_batch_B', 'transfer_batch_B', 'hold_batch_B/condition-release',
            'hold_batch_A', 'transfer_batch_A', 'hold_batch_A/condition-release')]
        for name in ('batch_B', 'batch_A'):
            assert f'"{name}","culsma_magnet_plate_endpoint"' in hsl
            assert f'"culsma_magnet_plate_endpoint","{name}"' in hsl
        for index in (0, 1):
            assert f'source{index}.Add("culsma_magnet_plate_endpoint","A1")' in hsl
        assert 'source0.Add("batch_B"' not in hsl
        assert 'source1.Add("batch_A"' not in hsl
    local_root = tmp_path / 'local'; local_root.mkdir()
    local_device, local_model, _ = station(local_root, 'magnet')
    result = local_model.execute(local_device.prepare_batch('local-batch', tuple(operations)), 'local')
    assert result.outcome == 'completed', result.evidence
    assert result.consumed_tips == 2
    assert {name: float(v['volume_uL']) for name, v in local_model.snapshot()['state']['vessels'].items()} == {'batch_A':100, 'batch_B':100}


def test_magnet_method_profile_has_no_sample_identity_parameter(tmp_path):
    from culsma_driver_hamilton.integrations.culsma_os.interactors.module_methods import HamiltonModuleMethodInteractor
    from culsma_driver_hamilton.interactors.instrument_settings_interactor import HamiltonInstrumentSettingsInteractor
    device, _, _ = station(tmp_path, 'magnet')
    config = deepcopy(device.configuration)
    config['processing']['magnet'].pop('labware')
    config['processing']['magnet']['labware_models'] = ['Ham_DW_Rgt_96_L']
    owner = HamiltonModuleMethodInteractor(config, 'r1', 'l1')
    module = next(m for m in owner.list_instrument_modules('test') if m.kind == 'magnet')
    definition, = owner.list_method_definitions(module)
    owner.validate_parameters(module, definition.method_id, definition.definition_revision, {})
    owner.validate_parameters(module, definition.method_id, definition.definition_revision, {'labware':['replaced_sample']})
    assert owner.default_profile_parameters(module) == {}
    details = HamiltonInstrumentSettingsInteractor(None).details('magnet', config, config['processing']['magnet'])
    assert details['Compatible plate models'] == 'Ham_DW_Rgt_96_L'
    assert 'Associated plate' not in details


@pytest.mark.parametrize('before,after', [
    ('::Initialize(7,', '::Initialize(1,'),
    ('StorePlateByPosition(moduleId,2,3,', 'StorePlateByPosition(moduleId,1,1,'),
    ('GetPlateByPosition(moduleId,2,3,', 'GetPlateByPosition(moduleId,1,1,'),
    ('IPG_CytomatToDeck(ML_STAR,"batch_B")', 'IPG_CytomatToDeck(ML_STAR,"DWP96_D1")'),
])
def test_cytomat_rejects_reverting_a_configured_argument_to_a_legacy_default(tmp_path, before, after):
    from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
    backend, content = native_cytomat_fixture(tmp_path)
    files, _ = HamiltonCytomatExchangeMethodInteractor().prepare(content, 37, 2,
        {'co2_percent':5, 'o2_percent':20, 'humidity_percent':90}, INSTANCE_EXCHANGE_PROFILE,
        'batch_B', port=7, stacker=2, level=3)
    name = 'cytomat_exchange_generated.hsl'
    source = files[name].decode('ascii').split('// $$author=')[0]
    assert before in source
    files[name] = make_hsl_artifact(name, source.replace(before, after).splitlines(), generation_time='2026-11-04 00:00').content
    artifacts = tuple(MethodArtifact(n, 'application/octet-stream', b, sha256(b).hexdigest()) for n,b in files.items())
    snapshot = backend.snapshot()
    result = backend.execute(SimulationBundleRequest(artifacts, {'entrypoint':name}), 'wrong-argument')
    assert result.outcome == 'rejected', result.evidence
    assert backend.snapshot() == snapshot


@pytest.mark.parametrize("route", ["batch", "magnet"])
def test_native_magnet_batch_keeps_channels_after_endpoint_remapping(tmp_path, route):
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from culsma_driver_hamilton.operations import TransferIntent, TransferAliquot
    from culsma_driver_hamilton.assembly import build_program_bundle_preparer
    from culsma_driver_hamilton.instruments.pipetting.traverse import MountedTravel
    from culsma_os.device_manager.instruments.execution_models import MagneticSeparationIntent, MagneticReleaseIntent
    device, _, _ = station(tmp_path, 'magnet')
    config = deepcopy(device.configuration)
    config['execution_strategy'] = 'batch'
    config['layout']['carriers']['plates'] = {'model': 'CAR_HHS_3DWP', 'track': '29'}
    for name in ('batch_A', 'batch_B'):
        config['layout']['labware'][name]['model'] = 'ABg_96_VB_DWP_2200ul'
    config['execution']['channel'].update(installed_indices=list(range(1,9)), available_indices=list(range(1,9)))
    config['execution']['tips']['available_positions'] = [str(i) for i in range(1,9)]
    config['processing']['magnet'].update(execution='venus_simulation', placement={'carrier':'plates', 'site':'3'})
    config['well_positions'] = {name: {f'{r}1': f'{r}1' for r in 'ABCDEFGH'} for name in ('batch_A', 'batch_B')}
    preparer = build_program_bundle_preparer()
    preparer.mounted_travel = MountedTravel(182.7, 205.7, 25, 42.5, 10)
    from test_pipetting_action_modules import ExampleActionModule
    from culsma_driver_hamilton.instruments.pipetting.action_modules import PipettingActionModules
    preparer.compiler.emitter.action_modules = PipettingActionModules((ExampleActionModule(),))
    owner = HamiltonDeviceExecutionInteractor(preparer, config, SimpleNamespace(supports_native_magnetic=True, validate=lambda plan: None))
    bindings = [SimpleNamespace(reference=ResolvedContainerRef(f'{name}_{row}'), allocation_step_id=f'alloc_{name}_{row}',
        labware=name, well=f'{row}1', capacity_uL=2000, carrier_position=f'{row}1', carrier_geometry=(8,12),
        carrier_instance_id=name, carrier_id=name) for name in ('batch_A','batch_B') for row in 'ABCDEFGH']
    targets = tuple(b.reference for b in bindings[:8])
    @dataclass(frozen=True)
    class MagneticTransfer(TransferIntent):
        producer_step_id: str = ''
    hold = MagneticSeparationIntent('hold', targets, 2)
    transfers = [MagneticTransfer(f'transfer_{i}', bindings[i+8].reference,
        (TransferAliquot(bindings[i].reference,10),), producer_step_id='hold') for i in range(8)]
    release = MagneticReleaseIntent('release', targets, 'hold')
    description = {'channel_batches': {'schema':'culsma_channel_batches_v1', 'batches':[
        [{'step_id':t.step_id,'channel':i+1} for i,t in enumerate(transfers)]]}}
    ops = tuple(SimpleNamespace(intent=i, bindings=bindings, description=description) for i in (hold,*transfers,release))
    if route == 'batch':
        prepared = owner.execution_batches.prepare('magnetic-eight', ops)
    else:
        from culsma_driver_hamilton.instruments.magnet.method import HamiltonPassiveMagnetMethodInteractor
        prepared = HamiltonPassiveMagnetMethodInteractor(owner).prepare('magnetic-eight', ops, 'plates', '3')
    hsl = next(a.content.decode() for a in prepared.artifacts if a.name == prepared.report['entrypoint'])
    aspirates = [line for line in hsl.splitlines() if 'stepResults = CulsmaPipetting::Channel_Aspirate_002(' in line]
    assert len(aspirates) == 1 and '"11111111"' in aspirates[0]
    for row in 'ABCDEFGH':
        assert f'channelPositions1.Add("culsma_magnet_plate_endpoint", "{row}1");' in hsl
    assert 'MountedTraverse(ML_STAR, channelPositions1, "11111111", 260.2)' in hsl
    assert 'MountedRetract(ML_STAR, "11111111", 260.2)' in hsl
    assert prepared.report['example_action'] == {'planned_steps': [t.step_id for t in transfers]}
    assert any(a.name == 'example-action.json' for a in prepared.artifacts)
