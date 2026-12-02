"""Saved model compatibility must retain mounted aspiration in the local model."""
import pytest

from culsma_driver_hamilton.assembly import build_configuration_profile
from culsma_driver_hamilton.aspiration.profiles import AspirationProfiles
from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor


def magnetic_configuration():
    config = {
        'mode': 'simulation',
        'layout': {'schema': 'hamilton_layout_proposal_v1', 'deck_model': 'STAR-54',
            'carriers': {'plates': {'model': 'CAR_HHS_3DWP', 'track': '29'},
                         'tips': {'model': 'CAR_5TIP', 'track': '10'}},
            'labware': {'sample': {'model': 'ABg_96_VB_DWP_2200ul', 'carrier': 'plates', 'site': '4'},
                        'second': {'model': 'ABg_96_VB_DWP_2200ul', 'carrier': 'plates', 'site': '2'},
                        'rack': {'model': 'HTF_L', 'carrier': 'tips', 'site': '4'}}},
        'execution': {'capacities_uL': {'sample': 2200, 'second': 2200},
            'channel': {'id': 'independent-channel-1'},
            'liquid_class': 'HighVolumeFilter_Water_DispenseJet_Empty',
            'pipetting': {'aspiration_height_mm': 2.5}},
        'well_positions': {'sample': {'F4': 'F4'}, 'second': {'F4': 'F4'}},
        'processing': {'magnet': {'module_id': 'magnet', 'kind': 'passive_rack',
            'execution': 'local_model_only', 'labware': ['sample']}}}
    return config


@pytest.mark.parametrize('saved', [False, True])
def test_mounted_rules_survive_configuration_normalization(saved):
    config = magnetic_configuration()
    if saved:
        config = HamiltonProcessingConfigurationInteractor().normalize(config)
        assert 'labware' not in config['processing']['magnet']
    profiles = AspirationProfiles(config, build_configuration_profile())
    for plate in ('sample', 'second'):
        assert profiles.support_for(plate, True) == 'magnet'
        assert profiles.support_for(plate, False) == 'home'
    rules = profiles.simulation_rules(['sample', 'second'], ['rack'])
    assert {(r['labware'], r['mounted']) for r in rules} == {
        (p, mounted) for p in ('sample', 'second') for mounted in (False, True)}
    assert profiles.select('second', 'F4', 'rack', 'independent-channel-1',
        config['execution']['liquid_class'], 'magnet', 200, 50).mode == 'capacitive'


@pytest.mark.parametrize('tip_model', ['HTF_L', 'ST_L.rck'])
def test_deep_well_low_volume_uses_calculated_fixed_height(tip_model):
    config = magnetic_configuration()
    config['layout']['labware']['rack']['model'] = tip_model
    if tip_model == 'ST_L.rck':
        config['execution']['liquid_class'] = 'StandardVolume_Water_DispenseJet_Empty'
    profiles = AspirationProfiles(config, build_configuration_profile())
    decision = profiles.select('sample', 'F4', 'rack', 'independent-channel-1',
        config['execution']['liquid_class'], 'home', 180, 160)
    assert decision.mode == 'fixed'
    assert decision.height_mm > 0
    arguments = decision.arguments()
    assert arguments['capacitiveLLD'][0] == arguments['liquidFollowing'][0] == 0
    assert arguments['liquidHeight'][0] == float(decision.height_mm)
    assert arguments['aspirateMode'][0] == 0
    assert profiles.select('sample', 'F4', 'rack', 'independent-channel-1',
        config['execution']['liquid_class'], 'home', 400, 50).mode == 'capacitive'
