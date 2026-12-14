from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import AspirationMethodSelector
from decimal import Decimal as D
from pathlib import Path

import pytest


def test_adaptive_sdk_discrete_modes_use_integer_variants():
    root = Path(__file__).parents[2]
    source = (root / 'src/culsma_driver_hamilton/instruments/pipetting/sdk/Channel_AdaptiveAspirate.hsl').read_text()
    # VENUS rejects a parsed floating-point 0 as TouchOffMode even though numerically equal.
    for array in ('l_arrAspMode', 'l_arrCLLD', 'l_arrLiquidFollowing', 'l_arrTouchOff'):
        assert f'{array}.SetAt(channel,choice.' not in source
        assert f'{array}.SetAt(channel,0)' in source
    assert 'if(choice.GetAt(3)==1) { l_arrTouchOff.SetAt(channel,1); }' in source

from culsma_driver_hamilton.instruments.pipetting.aspiration.detected import (
    DetectedSourceDecision, compile_volume_bands, decision_boundaries)
from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry


def geometry(conical=False):
    return Geometry.from_records(
        dict(volume_segments=[[10, 0, 0, 2]] if conical else [[3, 26, 0, 0], [10, 63, 0, 0]],
             inner_radius_mm=[[0, 0], [10, 10]] if conical else [[0, 3], [10, 5]], native_floor_mm=0),
        dict(outer_radius_mm=[[0, '.2'], [20, 1]], inlet_top_mm=0))


def limits():
    return dict(bottom_gap_mm='.1', z_error_mm='.1', side_gap_mm='.1', grid_mm='.1',
                max_height_mm=10, min_immersion_mm='.5',
                capacitive=dict(follow_depth_mm=2, bottom_gap_mm=1),
                fixed=dict(bottom_gap_mm=0, z_error_mm=0, min_immersion_mm=0))


@pytest.mark.parametrize('conical', [False, True])
@pytest.mark.parametrize('amount', [1, 5, 17, 30, 50, 140])
def test_live_table_matches_existing_selector_across_volumes(conical, amount):
    g, p = geometry(conical), limits()
    bands = compile_volume_bands(g, p, amount, 'profile')
    boundaries = decision_boundaries(g, p, amount)
    samples = set(boundaries)
    samples.update((a+b)/2 for a, b in zip(boundaries, boundaries[1:]))
    samples.update(g.volume_at(D(i)/100) for i in range(1, 1000, 7))
    for before in samples:
        matching = [b.decision for b in bands if b.contains(before)]
        expected = AspirationMethodSelector().assess(g, p, before, amount, 'profile').decision
        assert matching == ([] if expected is None else [expected]), (before, amount, matching, expected)


def test_unknown_fill_is_a_measured_decision_not_a_nominal_load():
    g, p = geometry(), limits()
    decision = AspirationMethodSelector().assess_detected_source(g, p, 'profile', 5).decision
    assert decision.mode == 'detected'
    assert decision.select_height(D(1)).mode == 'fixed'
    assert decision.select_height(D(7)).mode == 'capacitive'
    assert decision.select_height(D('.1')) is None
    assert 'livePolicy' in decision.arguments()
    assert decision.encode() == DetectedSourceDecision(g, decision.bands, 'other position').encode()


@pytest.mark.parametrize('override', [
    dict(source_volume_error_ul=2, draw_error_ul=1),
    dict(fixed=dict(height_mm='.4', min_immersion_mm=0)),
    dict(capacitive=dict(follow_depth_mm=1, min_detect_ul=50, max_detect_ul=300)),
])
def test_runtime_table_preserves_configured_policy(override):
    g, p = geometry(), dict(limits(), **override)
    bands = compile_volume_bands(g, p, 13, 'profile')
    for before in [D(i)/10 for i in range(1, 5190, 11)]:
        expected = AspirationMethodSelector().assess(g, p, before, 13, 'profile').decision
        assert next((b.decision for b in bands if b.contains(before)), None) == expected


def test_live_emptying_flags_apply_native_mode_and_following_independently():
    g, p = geometry(), dict(limits(), emptying_clearance_required='synthetic blocked fixed zero')
    decision = AspirationMethodSelector().assess_detected_source(g, p, 'profile', 141).decision
    selected = decision.select_height(D(4))
    assert selected.mode == 'aspirate_all' and selected.uses_following
    fields = decision.encode().rstrip(',').split(',')
    offset = 1 + 4 * int(D(fields[0]))
    band_index, = [i for i, b in enumerate(decision.bands) if b.contains(D(141))]
    assert D(fields[offset + 1 + band_index * 9 + 4]) == 3
    source = (Path(__file__).parents[2] / 'src/culsma_driver_hamilton/instruments/pipetting/sdk/Channel_AdaptiveAspirate.hsl').read_text()
    assert 'if(choice.GetAt(0)==2 || choice.GetAt(0)==3) { l_arrAspMode.SetAt(channel,2); }' in source
    assert 'if(choice.GetAt(0)==1 || choice.GetAt(0)==3) { l_arrCLLD.SetAt(channel,1); l_arrLiquidFollowing.SetAt(channel,1); }' in source
