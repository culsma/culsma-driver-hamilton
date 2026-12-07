"""Generate real methods, decode them, and execute independent plate state."""
from copy import deepcopy
from dataclasses import asdict
import json
from types import SimpleNamespace
import pytest

from processing_fixture import ProgramBundleFixture, SyntheticLabwareRepository
from culsma_driver_hamilton.assembly import build_transfer_compiler
from culsma_driver_hamilton.interactors.configuration_profile_interactor import HamiltonConfigurationProfileInteractor
from culsma_driver_hamilton.interactors.layout_export_interactor import HamiltonLayoutExportInteractor
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from culsma_driver_hamilton.interactors.bundle_layout_interactor import HamiltonBundleLayoutInteractor
from culsma_driver_hamilton.interactors.program_bundle_interactor import HamiltonProgramBundleInteractor
from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
from culsma_driver_hamilton.operations import ResolvedContainerRef
from culsma_driver_hamilton.processing_models import HamiltonThermalHoldIntent, HamiltonCentrifugeIntent, HamiltonMagneticIntent
from culsma_driver_hamilton.simulation.interactors import HamiltonLocalSimulationInteractor, HamiltonTransferSimulationInteractor
from culsma_driver_hamilton.simulation.repository import FileHamiltonSimulationRepository
from culsma_driver_hamilton.interactors.simulation_loading_interactor import HamiltonSimulationLoadingInteractor


def station(tmp_path, module):
    _, layout, execution, _ = ProgramBundleFixture.inputs()
    layout['labware'].pop('target')
    for index, name in enumerate(('batch_A', 'batch_B'), 1):
        layout['labware'][name] = {'model': 'Ham_DW_Rgt_96_L', 'carrier': 'plates', 'site': str(index)}
    execution['capacities_uL'] = {'source': 60000, 'batch_A': 2000, 'batch_B': 2000}
    settings = {
        'hhs': {'labware': ['batch_A'], 'module_id': 'heater', 'loading': 'declared_simulation_fixture',
                'connection_type': 'Vantage', 'device_count': 1, 'device_index': 1, 'peripherybox_node': 'B2'},
        'cytomat': {'labware': ['batch_A'], 'module_id': 'incubator', 'loading': 'declared_simulation_exchange_fixture',
                    'stacker': 2, 'level': 3, 'simulation_com_port': 7, 'end_environment': 'retain_requested',
                    'environment': {'co2_percent': 5, 'o2_percent': 20, 'humidity_percent': 90}},
        'centrifuge': {'labware': ['batch_A'], 'module_id': 'spin', 'loading': 'declared_simulation_fixture',
                       'adapter_id': '0', 'acceleration_percent': 100, 'deceleration_percent': 100},
        'magnet': {'labware': ['batch_A'], 'module_id': 'magnet', 'execution': 'local_model_only', 'kind': 'passive_rack'},
    }
    config = {'schema': 'culsma_hamilton_device_v1', 'device_id': 'test', 'mode': 'simulation',
              'layout': layout, 'execution': execution, 'bindings': {}, 'agent': {},
              'well_positions': {name: {'A1': '1'} for name in ('batch_A', 'batch_B')},
              'processing': {module: settings[module]}}
    raw = {'schema': 'culsma_hamilton_local_loadout_v1',
           'profile': {'profile_id': 'independent-test', 'channel_index': 1, 'min_volume_uL': '10',
                       'max_volume_uL': '300', 'volume_resolution_uL': '0.1', 'tip_capacity_uL': '300',
                       'liquid_classes': ['Water'], 'aspiration_heights_mm': ['2.5'], 'dispense_heights_mm': ['5']},
           'state': {'vessels': {name: {'capacity_uL': '2000', 'volume_uL': '100'} for name in ('batch_A', 'batch_B')},
                     'aliases': {name + '/1': name for name in ('batch_A', 'batch_B')},
                     'available_tips': ['tips/1', 'tips/2'], 'waste_positions': ['culsma_waste/1']}}
    HamiltonSimulationLoadingInteractor().configure_peripherals(raw, config)
    path = tmp_path / 'loadout.json'
    path.write_text(json.dumps(raw))
    backend = HamiltonLocalSimulationInteractor(FileHamiltonSimulationRepository(tmp_path / 'model'), path)
    codec = HamiltonNativeArchiveInteractor()
    exporter = HamiltonLayoutExportInteractor(SyntheticLabwareRepository(codec), codec, HamiltonConfigurationProfileInteractor().placement)
    preparer = HamiltonProgramBundleInteractor(HamiltonBundleLayoutInteractor(exporter), build_transfer_compiler())
    device = HamiltonDeviceExecutionInteractor(preparer, config, backend)
    bindings = [SimpleNamespace(reference=ResolvedContainerRef(name), allocation_step_id='alloc_' + name,
                               labware=name, well='A1', capacity_uL=2000, carrier_position='A1',
                               carrier_geometry=(8, 12), carrier_instance_id=name, carrier_id=name)
                for name in ('batch_A', 'batch_B')]
    return device, backend, bindings


@pytest.mark.parametrize('module', ['hhs', 'cytomat', 'centrifuge', 'magnet'])
def test_device_processes_b_then_a_with_exact_receipts(tmp_path, module):
    device, backend, bindings = station(tmp_path, module)
    operations = []
    for name in ('batch_B', 'batch_A'):
        targets = (ResolvedContainerRef(name),)
        if module == 'centrifuge':
            intent = HamiltonCentrifugeIntent(name, targets, 250, 'g', 2)
        elif module == 'magnet':
            intent = HamiltonMagneticIntent(name, targets, 2, None)
        else:
            intent = HamiltonThermalHoldIntent(name, targets, 37, 2)
        operations.append(SimpleNamespace(intent=intent, bindings=bindings, description={}))
        if module == 'magnet':
            release = HamiltonMagneticIntent(name + '_release', targets, 0, name)
            operations.append(SimpleNamespace(intent=release, bindings=bindings, description={}))
    prepared = device.prepare_batch('batch', tuple(operations))
    result = device.execute(prepared, 'trial')
    assert result['outcome'] == 'completed'
    state = backend.snapshot()['state']
    assert state['plate_locations'] == {'batch_A': 'deck:batch_A', 'batch_B': 'deck:batch_B'}
    assert float(state['virtual_time_seconds']) == 4
    assert {name: float(v['volume_uL']) for name, v in state['vessels'].items()} == {'batch_A': 100, 'batch_B': 100}
    assert backend.execute(prepared, 'trial').outcome == 'completed'
    assert backend.snapshot()['state'] == state


@pytest.mark.parametrize('count', [1, 25, 32, 33])
def test_batch_main_is_bounded_even_below_old_operation_threshold(tmp_path, count):
    device, backend, bindings = station(tmp_path, 'cytomat')
    operations = tuple(SimpleNamespace(
        intent=HamiltonThermalHoldIntent(f'hold_{i}', (bindings[i % 2].reference,), 37, 2),
        bindings=bindings, description={}) for i in range(count))
    prepared = device.prepare_batch('batch', operations)
    text = next(a.content.decode('latin1') for a in prepared.artifacts
                if a.name == prepared.report['entrypoint'])
    main = text.split('method main() void {', 1)[1]
    assert 'StorePlateByPosition' not in main
    assert 'STEP_BEGIN' not in main
    assert all(main.count(f'ExecuteStep{i}();') == 1 for i in range(count))
    result = backend.execute(prepared, 'trial')
    assert result.outcome == 'completed', result
    assert float(backend.snapshot()['state']['virtual_time_seconds']) == count * 2
    assert backend.snapshot()['state']['plate_locations'] == {
        'batch_A': 'deck:batch_A', 'batch_B': 'deck:batch_B'}


@pytest.mark.parametrize('module', ['hhs', 'cytomat'])
def test_thermal_preparation_uses_physical_well_after_logical_remapping(tmp_path, module):
    device, _, bindings = station(tmp_path, module)
    bindings[0].carrier_position = 'F4'
    intent = HamiltonThermalHoldIntent('heat', (bindings[0].reference,), 37, 2)
    interactor = device.heater_shaker if module == 'hhs' else device.incubation
    interactor.backend = SimpleNamespace(validate=lambda prepared: None)
    prepared = interactor.prepare(intent, bindings)
    assert prepared.report['labware'] == 'batch_A'
    # Logical F4 need not be a configured physical address; A1 must be valid.
    bindings[0].well = 'Z99'
    from culsma_driver_hamilton.models import MethodPreparationError
    with pytest.raises(MethodPreparationError) as error:
        interactor.prepare(intent, bindings)
    assert error.value.code.endswith('WELL_MAP_REQUIRED')
