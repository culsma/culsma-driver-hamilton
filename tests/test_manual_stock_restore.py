"""Explicit host declarations update the local stock model exactly once."""
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
import pytest
from culsma_driver_hamilton.interactors.consumable_replacement_interactor import HamiltonConsumableReplacementInteractor
from culsma_driver_hamilton.simulation.interactors import HamiltonTipLoadSimulationInteractor


class ModelFixture:
    def __init__(self):
        self.ledger = {'state': {'revision':0,'available_tips':['tips/2'], 'used_tips':['tips/1'],
                                 'blocked':False,'tip_attached':False}, 'attempts':{}}
        self.saves = 0
        self.repository = SimpleNamespace(lock=nullcontext, save=self.save)

    def initialize(self):
        return None, deepcopy(self.ledger)

    def save(self, ledger):
        self.saves += 1
        self.ledger = deepcopy(ledger)


def test_local_model_accepts_manual_refill_empty_and_repeated_restoration():
    from test_tip_selection import mixed_inputs
    model = ModelFixture()
    backend = SimpleNamespace(supports_tip_loads=True, tip_loads=HamiltonTipLoadSimulationInteractor(model))
    _, layout, execution, _ = mixed_inputs(('tips', 'other'))
    port = HamiltonConsumableReplacementInteractor({'mode':'simulation', 'layout':layout, 'execution':execution}, backend)
    declaration = {'request_id':'refill', 'source':'operator_declaration','mode':'simulation','positions':['20','21']}
    port.restore_operator_loads({'tips':declaration})
    assert backend.tip_loads.snapshot('tips')['available'] == ['20','21']
    assert not backend.tip_loads.snapshot('tips')['used']
    port.restore_operator_loads({'tips':declaration})
    assert model.saves == 1
    port.restore_operator_loads({'tips':{**declaration,'request_id':'empty','positions':[]}})
    assert backend.tip_loads.snapshot('tips')['available'] == []
    # The empty load retains the known installed addresses for a later refill.
    port.restore_operator_loads({'tips':{**declaration,'request_id':'refill-again'}})
    assert backend.tip_loads.snapshot('tips')['available'] == ['20','21']
    assert len(model.ledger['tip_load_events']) == 3


def test_model_update_accepts_installed_addresses_outside_its_stock_history():
    model = ModelFixture()
    loads = HamiltonTipLoadSimulationInteractor(model)
    before = loads.snapshot('tips')
    result = loads.replace('new-columns', before['token'], 'tips', ['9', '10'],
                           position_choices=[str(i) for i in range(1, 97)])
    assert result['status'] == 'applied'
    assert loads.snapshot('tips')['available'] == ['9', '10']
    assert result['previous']['used'] == ['1']
    current = loads.snapshot('tips')
    assert loads.replace('invalid', current['token'], 'tips', ['97'],
                         position_choices=[str(i) for i in range(1, 97)])['status'] == 'rejected'
    assert loads.snapshot('tips') == current


def test_physical_declaration_never_calls_local_or_native_backend():
    class ForbiddenBackend:
        @property
        def supports_tip_loads(self):
            raise AssertionError('Physical update must not inspect or dispatch a simulator load')
    port = HamiltonConsumableReplacementInteractor({'mode':'physical'}, ForbiddenBackend())
    port.restore_operator_loads({'tips': {'source':'operator_declaration','mode':'physical'}})


def test_local_model_rejects_busy_or_unknown_positions_without_changing_stock():
    model = ModelFixture()
    loads = HamiltonTipLoadSimulationInteractor(model)
    model.ledger['state']['tip_attached'] = True
    before = loads.snapshot('tips')
    assert loads.replace('busy',before['token'],'tips',['1'])['status'] == 'rejected'
    model.ledger['state']['tip_attached'] = False
    before = loads.snapshot('tips')
    assert loads.replace('unknown',before['token'],'tips',['99'])['status'] == 'rejected'
    assert model.saves == 0


def test_rejection_reports_facts_and_recovery_without_changing_model():
    from test_tip_selection import mixed_inputs
    model = ModelFixture()
    loads = HamiltonTipLoadSimulationInteractor(model)
    model.ledger['state']['tip_attached'] = True
    declined = loads.replace('box', 'old', 'tips', ['2'])
    assert declined['diagnostics'][0]['facts'] == dict(resource_id='tips', stale=True,
        blocked=False, tip_attached=True, running=False)
    _, layout, execution, _ = mixed_inputs(('tips', 'other'))
    port = HamiltonConsumableReplacementInteractor({'mode':'simulation', 'layout':layout, 'execution':execution},
        SimpleNamespace(supports_tip_loads=True, tip_loads=loads))
    declarations = {'tips': dict(request_id='box', source='operator_declaration',mode='simulation',positions=['2'])}
    with pytest.raises(ValueError) as failure:
        port.restore_operator_loads(declarations)
    top, cause = failure.value.diagnostics
    assert top['code'] == 'HAM_TIP_DECLARATION_UNAPPLIED'
    assert cause['facts']['tip_attached'] and not cause['facts']['stale']
    assert model.saves == 0
    model.ledger['state']['tip_attached'] = False
    port.restore_operator_loads(declarations)
    assert model.saves == 1
