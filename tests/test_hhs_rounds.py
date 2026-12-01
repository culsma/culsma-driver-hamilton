from types import SimpleNamespace
import pytest

from culsma_driver_hamilton.interactors.execution_batch_interactor import HamiltonExecutionBatchInteractor
from culsma_driver_hamilton.interactors.heater_shaker_interactor import HamiltonHeaterShakerConfigurationInteractor
from culsma_driver_hamilton.interactors.hhs_method_interactor import HamiltonHHSMethodInteractor
from culsma_driver_hamilton.models import MethodPreparationError


def station():
    rows = [{'id': p, 'model': 'ABg_96_VB_DWP_2200ul', 'category': 'labware', 'parent': 'default',
             'site': f'54T-{n}', 'origin_mm': [0,0,0], 'angle_deg': 0} for n,p in enumerate(('A','B','H'), 1)]
    return {'mode': 'simulation', 'execution_strategy': 'batch',
            'execution': {'capacities_uL': {'A': 2200, 'B': 2200}},
            'layout': {'schema': 'hamilton_layout_instances_v1', 'layout': {'objects': rows}},
            'processing': {'hhs': {'labware':['A','B'], 'module_id':'hhs', 'loading':'robot_transport_simulation',
                    'transport_endpoint':'H', 'device_count':1, 'device_index':1, 'peripherybox_node':'B1',
                    'connection_type':'Vantage'}}}


def test_only_transportable_plate_sets_advertise_exchange():
    c = station()
    settings = HamiltonHeaterShakerConfigurationInteractor()
    assert settings.capabilities(c)['orbital_shake']['hhs']['plates_per_round'] == 1
    c['layout']['layout']['objects'][1]['angle_deg'] = 90
    assert settings.capabilities(c)['thermal_hold']['hhs']['labware'] == ['A']
    c['processing']['hhs']['loading'] = 'declared_simulation_fixture'
    del c['processing']['hhs']['transport_endpoint']
    assert settings.capabilities(c)['thermal_hold']['hhs']['labware'] == ['A', 'B']
    c['processing']['hhs']['labware'] = ['A']
    assert settings.capabilities(c)['thermal_hold']['hhs']['plates_per_round'] == 1


def test_generated_exchange_uses_each_rounds_own_home_plate():
    c = station()
    module = dict(c['processing']['hhs'], step_labware={'r1':'B', 'r2':'A'})
    device = SimpleNamespace(configuration=c, heater_shaker=SimpleNamespace(emitter=HamiltonHHSMethodInteractor()))
    ops = [SimpleNamespace(intent=SimpleNamespace(step_id=r, capability='thermal_hold', temperature_celsius=37,
                                                  duration_seconds=10)) for r in ('r1','r2')]
    batch = HamiltonExecutionBatchInteractor(device)
    generated, *_ = batch.emit(ops, ['hhs','hhs'], {'hhs':module}, SimpleNamespace(artifacts=()), None,
                               SimpleNamespace(seconds=lambda value, _: value, traces=lambda _: []))
    text = generated.content.decode('latin1')
    moves = [line.strip() for line in text.splitlines() if line.strip().startswith('SetDeckTransportRoute(')]
    assert moves == [f'SetDeckTransportRoute("{a}","{b}");' for a,b in [('B','H'),('H','B'),('A','H'),('H','A')]]
    assert text.count('StartTempCtrl(hhsSelected,37,') == 2


def test_thermal_round_uses_os_selection_when_modules_share_plate():
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    heat, incubator = [SimpleNamespace(settings={'module_id': name, 'labware':['A','B']}) for name in ['heat','inc']]
    device = SimpleNamespace(heater_shaker=heat, incubation=incubator, cytomat_tubes=SimpleNamespace(matches=lambda _: False))
    target = SimpleNamespace(container_id='well')
    bindings = [SimpleNamespace(reference=target, labware='A')]
    select = HamiltonDeviceExecutionInteractor.select_thermal_interactor
    assert select(device, SimpleNamespace(targets=[target]), bindings, 'heat') is heat
    assert select(device, SimpleNamespace(targets=[target]), bindings, 'inc') is incubator
    with pytest.raises(MethodPreparationError):
        select(device, SimpleNamespace(targets=[target]), bindings, 'another')
