"""Replay the recorded failure at the policy boundary; no vendor or hardware I/O.

Native parsing and bottom-coordinate observations were obtained independently
from VENUS. These tests do not establish why its simulator returned that value.
"""
import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from culsma_driver_hamilton.assembly import build_configuration_profile
from culsma_driver_hamilton.instruments.pipetting.aspiration.profiles import AspirationProfiles


@pytest.fixture
def recorded_failure():
    path = Path(__file__).parents[1] / 'fixtures/liquid_level_simulation_failure.json'
    return json.loads(path.read_text())


@pytest.fixture
def original_policy(recorded_failure):
    f = recorded_failure
    configuration = dict(
        layout=dict(schema='hamilton_layout_proposal_v1', deck_model='STAR-54',
                    carriers={'carrier': {'track': '1'}, 'tipcarrier': {'track': '10'}},
                    labware={'source': dict(model=f['source_model'], carrier='carrier', site='1'),
                             'tips': dict(model=f['tip_model'], carrier='tipcarrier', site='1')}),
        execution=dict(pipetting={}, liquid_class=f['liquid_class'], channel={'id': f['channel']}))
    return AspirationProfiles(configuration, build_configuration_profile()).select(
        'source', '2', 'tips', f['channel'], f['liquid_class'], 'home', None, D(f['requested_volume_ul']))


def test_recorded_negative_surface_cannot_select_an_aspiration(recorded_failure, original_policy):
    f = recorded_failure
    # The native coordinate diagnostic, not this Python test, parsed the string.
    surface = D(f['parsed_channel_1_mm']) - D(f['native_bottom_mm'])
    assert surface == D(f['relative_surface_mm']) == D('-12.6')
    with pytest.raises(ValueError, match='nonnegative'):
        original_policy.select_height(surface)


@pytest.mark.parametrize('deck_bottom', ['92', '136', '170'])
@pytest.mark.parametrize('relative_height,expected_mode', [('1.4', 'fixed'), ('7', 'capacitive')])
def test_valid_coordinate_controls_preserve_method_across_deck_placements(
        original_policy, deck_bottom, relative_height, expected_mode):
    # Explicit synthetic controls: move BOTH coordinates together. Changing the
    # real tube's placement merely to make 123.4 fit is not a valid repair.
    bottom = D(deck_bottom)
    reading = bottom + D(relative_height)
    selected = original_policy.select_height(reading - bottom)
    assert selected.mode == expected_mode
    if expected_mode == 'fixed':
        assert selected.height_mm == D('1.2')


def test_valid_but_insufficient_surface_does_not_authorize_five_ul(original_policy):
    # A nonnegative coordinate alone is insufficient: there must be enough
    # liquid for the requested draw and a usable aspiration method.
    assert original_policy.select_height(D('.1')) is None


def test_pinned_sdk_simulation_surface_still_passes_through_ordinary_selector(original_policy):
    # SDK Tools_Helper::GetLLDFromChannels uses this synthetic surface, not the
    # absolute native simulator reading. It is not a claim about a loaded tube.
    selected = original_policy.select_height(D('10'))
    assert selected.mode == 'capacitive'
    assert selected.arguments()['liquidFollowing'][0] == 1
    # The fixture does not disable geometry validation for other containers.
    with pytest.raises(ValueError, match='outside container'):
        original_policy.select_height(original_policy.geometry.wall[-1][0] + 1)


def test_generated_surface_adapter_is_mode_scoped_and_preserves_raw_receipt():
    root = Path(__file__).parents[2]
    generated = (root / 'src/culsma_driver_hamilton/instruments/pipetting/sdk/Channel_AdaptiveAspirate.hsl').read_text()
    template = (root / 'tools/adaptive_aspiration.hsl.in').read_text()
    assert generated.startswith(template)
    helper = template.split('function LiveAspirationSurface(', 1)[1].split('// Runtime selection', 1)[0]
    assert 'if(simulationMode==1)' in helper
    assert 'return(10.0);' in helper
    assert 'return(measuredLevel-bottom);' in helper
    assert 'physical_measurement=0' in helper
    assert '123.4' not in helper
    assert 'surface=LiveAspirationSurface(StepReturn::GetLastLiquidLevel(channel+1,levelResult.GetAt(2)),bottom,GetSimulationMode());' in generated
    assert generated.index('SURFACE value=') < generated.index('surface=LiveAspirationSurface(')
    assert generated.index('surface=LiveAspirationSurface(') < generated.index('choice=LiveAspirationChoice(livePolicy,surface);')


def test_sdk_simulation_behavior_has_pinned_provenance():
    from hashlib import sha256
    from culsma_driver_hamilton.instruments.pipetting.catalog import SdkPipettingCatalog

    artifacts = SdkPipettingCatalog().load()
    manifest = json.loads(next(a.content for a in artifacts if a.name.endswith('/provenance.json')))
    entry = next(r for r in manifest['files'] if r['name'] == 'Channel_AdaptiveAspirate.hsl')
    assert manifest['commit'] == '842145551fbea9bb3dfebf7d71a2380fae155532'
    assert entry['simulation_behavior'] == {
        'source': 'sdk_method_structure/Library/Tools_Helper.hsi',
        'source_sha256': '3b3719c93928b0e50eba35dd80f2201d10c868bd5a0830a0023b65124ced59fc',
        'function': 'TOOLS_HELPER::GetLLDFromChannels',
        'height_from_bottom_mm': 10, 'physical_measurement': False}
    source = next(a.content for a in artifacts if a.name.endswith('/Channel_AdaptiveAspirate.hsl'))
    assert sha256(source).hexdigest() == entry['sha256']
