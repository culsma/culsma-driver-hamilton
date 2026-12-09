"""Saved model compatibility must retain mounted aspiration in the local model."""
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import AspirationMethodSelector
import pytest
from decimal import Decimal as D

from culsma_driver_hamilton.assembly import build_configuration_profile
from culsma_driver_hamilton.instruments.pipetting.aspiration.profiles import AspirationProfiles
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


@pytest.mark.parametrize('support', ['home', 'magnet'])
@pytest.mark.parametrize('amount', ['65', '200'])
@pytest.mark.parametrize('remaining', ['0', '0.001', '2.5', '7.5', '20', '25', '100'])
def test_nominal_fixed_height_policy_covers_residuals_without_special_cases(support, amount, remaining):
    from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry

    config = magnetic_configuration()
    config['layout']['labware']['rack']['model'] = 'ST_L.rck'
    liquid = config['execution']['liquid_class'] = 'StandardVolume_Water_DispenseJet_Empty'
    profiles = AspirationProfiles(config, build_configuration_profile())
    record = profiles.resolve('sample', 'rack', 'independent-channel-1', liquid, support)
    geometry = Geometry.from_records(record['container'], record['tip'])
    fixed, low, _ = AspirationMethodSelector().bounds(geometry, record['limits'], 'fixed')
    automatic, auto_low, _ = AspirationMethodSelector().bounds(geometry, record['limits'], 'capacitive')
    assert fixed['bottom_gap_mm'] == fixed['z_error_mm'] == low == 0
    assert automatic['z_error_mm'] == automatic['bottom_gap_mm'] == .1
    assert auto_low == D('.2')
    before = D(amount) + D(remaining)
    decision = profiles.select('sample', 'F4', 'rack', 'independent-channel-1',
                               liquid, support, before, D(amount))
    args = decision.arguments()
    if D(remaining) == 0:
        assert decision.mode == 'aspirate_all'
        assert decision.height_mm == 0
        assert args['aspirateMode'][0] == 2
    elif decision.mode == 'fixed':
        assert args['aspirateMode'][0] == 0  # A small remainder is not emptying.
        assert geometry.fits(decision.height_mm, D('.1'))
        assert geometry.volume_at(decision.height_mm) < D(remaining)
        assert geometry.volume_at(decision.height_mm + D('.1')) >= D(remaining)
        assert args['capacitiveLLD'][0] == args['liquidFollowing'][0] == 0
        assert args['liquidHeight'][0] == float(decision.height_mm)
    else:
        assert D(remaining) == 100 and decision.mode == 'capacitive'


def test_nominal_fixed_policy_preserves_geometry_and_explicit_error_constraints():
    from dataclasses import replace
    from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry

    config = magnetic_configuration()
    config['layout']['labware']['rack']['model'] = 'ST_L.rck'
    profiles = AspirationProfiles(config, build_configuration_profile())
    record = profiles.resolve('sample', 'rack', 'independent-channel-1',
                              'StandardVolume_Water_DispenseJet_Empty', 'home')
    geometry = Geometry.from_records(record['container'], record['tip'])
    limits = record['limits']
    assert AspirationMethodSelector().assess(geometry, limits, 207.5, 200, 'test').decision.height_mm == D('.2')
    assert AspirationMethodSelector().assess(replace(geometry, native_floor=D('.4')), limits, 207.5, 200, 'test').decision is None
    oversized = replace(geometry, tip=((D(0), D(5)), (D(52), D(5))))
    assert AspirationMethodSelector().assess(oversized, limits, 207.5, 200, 'test').decision is None
    explicit = dict(limits, fixed={**limits['fixed'], 'z_error_mm': .1, 'bottom_gap_mm': .1})
    assert AspirationMethodSelector().assess(geometry, explicit, 207.5, 200, 'test').decision is None
    assert AspirationMethodSelector().assess(geometry, limits, 200, 201, 'test').decision is None


@pytest.mark.parametrize('support', ['home', 'magnet'])
def test_filtered_50ul_tip_uses_its_geometry_and_low_volume_branch(support):
    config = magnetic_configuration()
    config['hardware_profiles'] = {'installations': {'magnet': {'profile': {'id': 'ariumlab_x96plt', 'revision': 2, 'sha256': 'c23d5d74f20b33b694e013a98f94648eba415742fbefbb686af8aa479b7abe4c'}}}}
    config['layout']['labware']['rack']['model'] = 'TIP_50ulF_L.rck'
    liquid = config['execution']['liquid_class'] = 'Tip_50ulFilter_Water_DispenseJet_Empty'
    profiles = AspirationProfiles(config, build_configuration_profile())
    record = profiles.resolve('sample', 'rack', 'independent-channel-1', liquid, support)
    assert record['tip']['outer_radius_mm'] == [['0', '0.2'], ['42.4', '3.4']]
    low = profiles.select('sample', 'F4', 'rack', 'independent-channel-1', liquid, support, 40, 30)
    assert low.mode == 'fixed'
    assert low.arguments()['capacitiveLLD'][0] == 0
    assert low.arguments()['liquidFollowing'][0] == 0
    assert low.height_mm >= 0
    assert profiles.select('sample', 'F4', 'rack', 'independent-channel-1', liquid, support, 400, 30).mode == 'capacitive'
    empty = profiles.select('sample', 'F4', 'rack', 'independent-channel-1', liquid, support, 40, 40)
    assert empty.mode == 'aspirate_all' and empty.height_mm == 0
