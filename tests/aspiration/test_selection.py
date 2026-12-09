from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import AspirationMethodSelector
from decimal import Decimal as D

import pytest

from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry, number, radius_at

# Synthetic geometry, never installed in the driver catalogue.
CONTAINER = dict(volume_segments=[[8, 0, 0, str(D(4)/3)]],
                 inner_radius_mm=[[0, 0], [8, 8]], native_floor_mm=0)
TIP = dict(outer_radius_mm=[[0, 1], [10, 1]], inlet_top_mm=0)
LIMITS = dict(side_gap_mm='0.1', bottom_gap_mm='0.2', max_height_mm=8, z_error_mm='0.05',
              min_immersion_mm='0.25', grid_mm='0.1', fixed={},
              capacitive=dict(min_detect_ul=120, max_detect_ul=600, follow_depth_mm=1))


@pytest.mark.parametrize('before,amount,radius,inlet,expected,height', [
    (160, 30, 1, 0, 'capacitive', 0), (40, 30, 1, 0, 'fixed', '1.6'),
    (160, 150, 1, 0, 'fixed', '1.6'), (40, 30, 1, '.2', 'fixed', '1.4'),
    (40, 30, '2.1', 0, None, None), (40, 30, '1.49', 0, None, None)])
def test_per_stroke_selection(before, amount, radius, inlet, expected, height):
    tip = dict(outer_radius_mm=[[0, radius], [10, radius]], inlet_top_mm=inlet)
    result = AspirationMethodSelector().select(Geometry.from_records(CONTAINER, tip), LIMITS, before, amount, 'fixture')
    if expected is None:
        assert result is None
    else:
        assert result.mode == expected and result.height_mm == D(height)


def test_native_floor_and_touch_offset_bound_grid():
    geometry = Geometry.from_records(dict(CONTAINER, native_floor_mm='1.7'), TIP)
    assert AspirationMethodSelector().select(geometry, LIMITS, 40, 30, 'test') is None
    geometry = Geometry.from_records(CONTAINER, TIP)
    assert AspirationMethodSelector().select(geometry, dict(LIMITS, fixed={'contact_height_mm': '0.3'}), 40, 30, 'test') is None
    decision = AspirationMethodSelector().select(geometry, dict(LIMITS, fixed={'contact_height_mm': '1.1'}), 40, 30, 'test')
    args = decision.arguments()
    assert args['liquidHeight'][0] == 1.6 and args['aspPosAboveTouch'][0] == 0.5
    assert args['touchOff'][0] == 1 and args['capacitiveLLD'][0] == 0


def test_calibrated_volume_uncertainty_applies_to_detection_and_final_liquid():
    geometry = Geometry.from_records(CONTAINER, TIP)
    assert AspirationMethodSelector().select(geometry, LIMITS, 120, 30, 'test').mode == 'capacitive'
    uncertain = dict(LIMITS, source_volume_error_ul=2, draw_error_ul=1)
    assert AspirationMethodSelector().select(geometry, uncertain, 120, 30, 'test').mode == 'fixed'
    assert AspirationMethodSelector().select(geometry, uncertain, 40, 38, 'test') is None


def test_piecewise_curve_and_shoulder():
    container = dict(CONTAINER, volume_segments=[[2, 1, 2, 0], [8, 4, 0, 0]])
    geometry = Geometry.from_records(container, dict(TIP, outer_radius_mm=[[0, 1], [1, 3], [10, 3]]))
    assert geometry.volume_at(D(2)) == 10 and geometry.volume_at(D(4)) == 18
    assert radius_at(geometry.tip, D('0.5')) == 2
    assert not geometry.fits(D('1.5'), D('0.1')) and geometry.fits(D('2.1'), D('0.1'))
    with pytest.raises(ValueError):
        number('NaN')


@pytest.mark.parametrize('height,valid', [('1.3', True), ('1.6', True), ('1.7', False), ('1.35', False), ('0.1', False)])
def test_explicit_fixed_height_is_preserved_or_rejected(height, valid):
    limits = {k: v for k, v in LIMITS.items() if k != 'capacitive'}
    limits['fixed'] = {'height_mm': height}
    result = AspirationMethodSelector().select(Geometry.from_records(CONTAINER, TIP), limits, 40, 30, 'explicit')
    assert (result is not None) is valid
    if result:
        assert result.mode == 'fixed' and result.height_mm == D(height)


def test_fixed_policy_is_independent_of_automatic_immersion():

    geometry = Geometry.from_records(CONTAINER, TIP)
    limits = dict(LIMITS, min_immersion_mm=2, fixed={'min_immersion_mm': '0.25'})
    result = AspirationMethodSelector().assess(geometry, limits, 40, 30, 'synthetic')
    assert result.decision.mode == 'fixed'
    assert result.decision.height_mm == D('1.6')
    assert result.automatic_reason != 'feasible'
    assert result.fixed_reason == 'feasible'


def test_zero_height_requires_profile_geometry_and_method_to_admit_zero():

    # Flat-bottom synthetic vessel. This does not change an installed definition.
    container = dict(volume_segments=[[10, '26.4391', 0, 0]],
                     inner_radius_mm=[[0, 3], [10, 3]], native_floor_mm=0)
    geometry = Geometry.from_records(container, TIP)
    limits = dict(LIMITS, bottom_gap_mm=0, z_error_mm=0,
                  fixed={'height_mm': 0, 'min_immersion_mm': '0.1'})
    result = AspirationMethodSelector().assess(geometry, limits, 40, 30, 'synthetic')
    assert result.decision.mode == 'fixed'
    assert result.decision.arguments()['liquidHeight'][0] == 0
    geometry = Geometry.from_records(dict(container, native_floor_mm=1), TIP)
    blocked = AspirationMethodSelector().assess(geometry, limits, 40, 30, 'synthetic')
    assert blocked.decision is None
    assert 'installed floor=1' in blocked.fixed_reason


def test_public_branch_assessments_and_geometry_floor():

    geometry = Geometry.from_records(CONTAINER, TIP)
    policy, low, high = AspirationMethodSelector().bounds(geometry, LIMITS, 'fixed')
    assert (low, high) == (D('.25'), D('7.95'))
    assert AspirationMethodSelector().lowest_grid_height(geometry, low, D('.1'), D('.05'), D('.1')) == D('1.2')
    automatic, reason = AspirationMethodSelector().assess_automatic(geometry, LIMITS, D(160), D(160), D(130), 'fixture')
    assert automatic.mode == 'capacitive' and reason == 'feasible'
    fixed, reason = AspirationMethodSelector().assess_fixed(geometry, LIMITS, D(10), 'fixture')
    assert fixed.height_mm == D('1.6') and reason == 'feasible'


def test_zero_immersion_still_requires_liquid_over_the_opening():

    container = dict(volume_segments=[[10, 10, 0, 0]],
                     inner_radius_mm=[[0, 3], [10, 3]], native_floor_mm=0)
    geometry = Geometry.from_records(container, TIP)
    limits = dict(LIMITS, bottom_gap_mm=0, z_error_mm=0,
                  fixed={'height_mm': 1, 'min_immersion_mm': 0})
    assert AspirationMethodSelector().assess_fixed(geometry, limits, D(10), 'fixture')[0] is None


def test_emptying_is_only_selected_at_exact_nominal_zero():

    geometry = Geometry.from_records(CONTAINER, TIP)
    decision, _ = AspirationMethodSelector().assess_fixed(geometry, LIMITS, D(0), 'fixture', empty_from=D(200))
    assert decision.mode == 'aspirate_all'
    assert decision.arguments()['aspirateMode'][0] == 2
    assert decision.height_mm == D('1.2')
    assert AspirationMethodSelector().select(geometry, LIMITS, 200, 200, 'fixture') == decision
    uncertain = dict(LIMITS, source_volume_error_ul=1, draw_error_ul=1)
    assert AspirationMethodSelector().select(geometry, uncertain, 200, 200, 'fixture') == decision
    assert AspirationMethodSelector().select(geometry, LIMITS, 200, 201, 'fixture') is None
    assert AspirationMethodSelector().select(geometry, LIMITS, 200, '199.999', 'fixture') is None
    assert AspirationMethodSelector().select(geometry, dict(LIMITS, source_volume_error_ul=1), 200, 199, 'fixture') is None
    assert AspirationMethodSelector().select(geometry, LIMITS, 0, 1, 'fixture') is None


@pytest.mark.parametrize('stock,draw,remaining', [
    ('70.30000000000001', '70.3', '0'),
    ('59.89999999999999', '59.9', '0'),
    ('70.4', '70.3', '0.1'),
    ('70.2', '70.3', '-0.1'),
    ('0', '0.1', '-0.1'),
])
def test_remaining_after_aspiration(stock, draw, remaining):
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import remaining_after_aspiration

    assert remaining_after_aspiration(D(stock), D(draw)) == D(remaining)
    method = AspirationMethodSelector().select(Geometry.from_records(CONTAINER, TIP), LIMITS, stock, draw, 'fixture')
    assert (method is not None and method.mode == 'aspirate_all') == (remaining == '0')


@pytest.mark.parametrize('steps', [-9, -8, 8, 9])
def test_depletion_matches_os_material_precision_boundary(steps):
    from math import ulp
    from culsma.runtime.material.precision import material_amounts_close
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import remaining_after_aspiration

    draw = 70.3
    stock = draw + steps * ulp(draw)
    remaining = remaining_after_aspiration(D(str(stock)), D(str(draw)))
    assert (remaining == 0) == material_amounts_close(stock, draw) == (abs(steps) <= 8)


def test_external_stock_uses_live_detection_without_inventing_fill_or_emptying():
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import material_snapshot
    from types import SimpleNamespace
    geometry = Geometry.from_records(CONTAINER, TIP)
    decision = AspirationMethodSelector().assess_detected_source(geometry, LIMITS, 'fixture', 5).decision
    assert decision.mode == 'detected'
    args = decision.arguments()
    assert 'livePolicy' in args
    assert args['aspirateMode'][0] == 0
    for declared in (5, 10, 100, 1000):
        item = SimpleNamespace(reference=SimpleNamespace(container_id='source'),
                               volume_uL=declared, physical_volume_known=False)
        assert material_snapshot((item,)) == {'source': None}
    # Detection failure must not silently become a blind fixed-height action.
    no_detection = dict(LIMITS, capacitive={})
    assert AspirationMethodSelector().assess_detected_source(geometry, no_detection, 'fixture').decision is None
