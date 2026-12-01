import pytest

from culsma_driver_hamilton.interactors.centrifuge_tolerance_interactor import HamiltonCentrifugeToleranceInteractor
from culsma_driver_hamilton.interactors.centrifuge_interactor import HamiltonCentrifugeConfigurationInteractor
from culsma_driver_hamilton.models import MethodPreparationError


def test_default_and_explicit_station_policy():
    helper = HamiltonCentrifugeToleranceInteractor()
    result = helper.resolve({})
    assert result == {'balance_policy': {'rated_imbalance_mg': 50000, 'tolerance_factor': .5},
                      'balance_policy_source': 'lower_published_hig_family_rating'}
    result['balance_policy']['tolerance_factor'] = .1
    assert helper.resolve({})['balance_policy']['tolerance_factor'] == .5
    policy = {'rated_imbalance_mg': 100000, 'tolerance_factor': .4}
    result = helper.resolve({'balance_policy': policy})
    assert result == {'balance_policy': policy, 'balance_policy_source': 'station_configuration'}
    assert helper.resolve({'sample_pair_tolerance_mg': 0}) == {'sample_pair_tolerance_mg': 0}


@pytest.mark.parametrize('policy', [None, {}, {'rated_imbalance_mg': 50000},
    {'rated_imbalance_mg': 0, 'tolerance_factor': .5},
    {'rated_imbalance_mg': True, 'tolerance_factor': .5},
    {'rated_imbalance_mg': float('nan'), 'tolerance_factor': .5},
    *[{'rated_imbalance_mg': 50000, 'tolerance_factor': f}
      for f in (0, -1, 1.01, True, float('inf'), '0.5')]])
def test_invalid_policy_is_rejected(policy):
    with pytest.raises(MethodPreparationError):
        HamiltonCentrifugeToleranceInteractor().resolve({'balance_policy': policy})


def test_conflicting_policy_and_invalid_legacy_value():
    helper = HamiltonCentrifugeToleranceInteractor()
    with pytest.raises(MethodPreparationError):
        helper.resolve({'sample_pair_tolerance_mg': 0, 'balance_policy': helper.default_policy})
    with pytest.raises(MethodPreparationError):
        helper.resolve({'sample_pair_tolerance_mg': -1})


def test_policy_published_to_os_capability(monkeypatch):
    helper = HamiltonCentrifugeConfigurationInteractor()
    settings = {'labware': ['E4', 'E2'], 'module_id': 'hig', 'loading': 'robot_transport_simulation',
                'transport_profile': 'native_instance_exchange_v1'}
    monkeypatch.setattr(helper, 'validate', lambda config: settings)
    capability = helper.capabilities({})['centrifuge']['hig']
    assert capability['sample_bucket_count'] == 2
    assert capability['balance_policy'] == {'rated_imbalance_mg': 50000, 'tolerance_factor': .5}
    assert 'sample_pair_tolerance_mg' not in capability
    settings['balance_policy'] = {'rated_imbalance_mg': 50000, 'tolerance_factor': .2}
    assert helper.capabilities({})['centrifuge']['hig']['balance_policy']['tolerance_factor'] == .2
