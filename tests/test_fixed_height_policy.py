"""Nominal near-bottom planning reaches SDK arguments without changing volume."""
from copy import deepcopy

import pytest

from culsma_driver_hamilton.assembly import build_configuration_profile, build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.aspiration.profiles import AspirationProfiles
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection
from processing_fixture import ProgramBundleFixture


@pytest.mark.parametrize('before,amount,height,mode', [
    (207.5, 200, .2, 0), (72.5, 65, .2, 0), (180, 160, .7, 0),
    (65.001, 65, 0, 0), (200, 200, 0, 2),
])
def test_native_aspiration_preserves_requested_volume_and_calculated_height(before, amount, height, mode):
    program, layout, execution, bindings = ProgramBundleFixture.inputs()
    layout['carriers']['deep_plates'] = {'model': 'CAR_HHS_3DWP', 'track': '29'}
    layout['labware']['source'] = {'model': 'ABg_96_VB_DWP_2200ul', 'carrier': 'deep_plates', 'site': '2'}
    layout['labware']['tips']['model'] = 'ST_L.rck'
    execution['channel']['id'] = 'independent-channel-1'
    execution['liquid_class'] = 'StandardVolume_Water_DispenseJet_Empty'
    execution['capacities_uL']['source'] = 2200
    bindings[0]['position'] = 'A2'
    program['material_snapshots'] = [
        {'resolved_source': before, 'resolved_target': 0},
        {'resolved_source': before - amount, 'resolved_target': amount},
    ]
    program['transfers'][0]['aliquots'][0]['volume_uL'] = amount
    original = deepcopy(program)
    profiles = AspirationProfiles({'layout': layout, 'execution': execution}, build_configuration_profile())
    selection = StrokeSelection(profiles, {
        program['transfers'][0]['step_id']: program['material_snapshots'][0],
    })
    result, _, _ = build_program_bundle_preparer().compile(
        program, layout, execution, bindings, aspiration=selection)
    action, = [a for a in result.fragments[0].actions if a.native_action == 'aspirate']
    params = {arg.name: arg.value for arg in action.arguments}
    assert action.stroke.volume_uL == amount
    assert params['liquidHeight'] == height
    assert params['aspirateMode'] == mode
    assert params['capacitiveLLD'] == params['liquidFollowing'] == params['submergeDepth'] == 0
    assert program == original
