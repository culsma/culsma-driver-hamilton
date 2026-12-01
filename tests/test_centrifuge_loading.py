from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.interactors.centrifuge_balance_interactor import HamiltonCentrifugeBalanceInteractor
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.operations import ResolvedContainerRef


@pytest.mark.parametrize(('targets', 'bucket_zero', 'second_role'), [
    ((0,), 'E4', 'counterbalance'), ((1,), 'E2', 'counterbalance'),
    ((0, 1), 'E4', 'sample'), ((1, 0), 'E4', 'sample'),
])
def test_cycle_loading_assigns_roles_per_spin(targets, bucket_zero, second_role):
    bindings = [SimpleNamespace(labware=plate, carrier_position='A1', reference=ResolvedContainerRef(plate))
                for plate in ('E4', 'E2')]
    settings = {'labware': ['E4', 'E2'], 'transport_profile': 'native_instance_exchange_v1'}
    plan = {'buckets': {'0': bucket_zero, '1': 'E2' if bucket_zero == 'E4' else 'E4'},
            'roles': {'0': 'sample', '1': second_role}}
    helper = HamiltonCentrifugeBalanceInteractor()
    cycle = helper.cycle_loading(settings, [bindings[i].reference for i in targets], bindings, plan)
    assert cycle['roles'] == {'0': 'sample', '1': second_role}
    assert cycle['buckets']['0'] == bucket_zero
    assert set(cycle['buckets'].values()) == {'E2', 'E4'}
    with pytest.raises(MethodPreparationError):
        helper.cycle_loading(settings, [bindings[0].reference], bindings[:1], plan)
    extra = SimpleNamespace(labware='E2', carrier_position='B2', reference=ResolvedContainerRef('other'))
    with pytest.raises(MethodPreparationError, match='All bound wells'):
        helper.cycle_loading(settings, [b.reference for b in bindings], [*bindings, extra], plan)
    with pytest.raises(MethodPreparationError, match='OS-checked'):
        helper.cycle_loading(settings, [bindings[i].reference for i in targets], bindings)
    with pytest.raises(MethodPreparationError, match='OS-checked'):
        helper.cycle_loading(settings, [bindings[i].reference for i in targets], bindings,
                             {**plan, 'buckets': {'0': 'E4', '1': 'E4'}})


def test_registered_sites_can_include_the_preferred_counterplate(monkeypatch):
    from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor

    def plate(self, configuration, names, code):
        return {'model': 'matched', 'carrier': 'rack', 'site': names[0]}

    monkeypatch.setattr(HamiltonProcessingLabwareInteractor, 'require_plate', plate)
    helper = HamiltonCentrifugeBalanceInteractor()
    settings = {'labware': ['E4', 'E2'], 'transport_profile': 'native_instance_exchange_v1'}
    helper.validate({}, settings)
    helper.validate({}, {**settings, 'balance_labware': 'E2'})
    with pytest.raises(MethodPreparationError, match='distinct'):
        helper.validate({}, {**settings, 'labware': ['E4', 'E4']})
