"""Independent numerical and native-record checks; no device or liquid simulation."""
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import AspirationMethodSelector
from collections import Counter
from decimal import Decimal as D
from pathlib import Path
from struct import unpack_from

import pytest

from culsma_driver_hamilton.assembly import build_configuration_profile
from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry
from culsma_driver_hamilton.instruments.pipetting.aspiration.profiles import AspirationProfiles
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor


@pytest.mark.parametrize('remaining,automatic', [('21.99', False), ('22', True), ('22.01', True)])
@pytest.mark.parametrize('amount', [5, 50, 150])
def test_two_mm_following_checks_terminal_surface_not_starting_surface(remaining, automatic, amount):
    # Cylinder: 10 uL/mm. Lowest legal tip position .2 mm, following 2 mm:
    # the terminal surface must be >= 2.2 mm, hence >= 22 uL AFTER the draw.
    geometry = Geometry.from_records(
        dict(volume_segments=[[30, 10, 0, 0]], inner_radius_mm=[[0, 3], [30, 3]], native_floor_mm=0),
        dict(outer_radius_mm=[[0, '.2'], [40, '.2']], inlet_top_mm=0))
    limits = dict(grid_mm='.1', bottom_gap_mm='.1', z_error_mm='.1', side_gap_mm='.1',
                  min_immersion_mm='.5', max_height_mm=30, capacitive=dict(follow_depth_mm=2))
    result = AspirationMethodSelector().assess(geometry, limits, D(remaining) + amount, amount, 'analytic cylinder')
    assert (result.decision is not None) is automatic
    if not automatic:
        assert 'terminal surface >= 2.2 mm' in result.automatic_reason
    else:
        args = result.decision.arguments()
        assert args['submergeDepth'][0] == 2
        assert args['capacitiveLLD'][0] == args['liquidFollowing'][0] == 1
        assert D(remaining) / 10 - D(str(args['submergeDepth'][0])) >= D('.2')


@pytest.mark.parametrize('names,position', [(('stock', 'tips'), '31'), (('other_source', 'other_rack'), '7')])
def test_recorded_low_tube_surface_selects_fixed_height_before_five_ul_draw(names, position):
    source, rack = names
    liquid = 'Tip_50ulFilter_Water_DispenseJet_Empty'
    configuration = dict(
        layout=dict(schema='hamilton_layout_proposal_v1', deck_model='STAR-54',
                    carriers={'carrier': {'track': '1'}, 'tipcarrier': {'track': '10'}},
                    labware={source: dict(model='SMP_CAR_32_EPIL_A01_2.0mLTubes.rck', carrier='carrier', site='1'),
                             rack: dict(model='TIP_50ulF_L.rck', carrier='tipcarrier', site='1')}),
        execution=dict(pipetting={}, liquid_class=liquid, channel={'id': 'independent-channel-1'}))
    profiles = AspirationProfiles(configuration, build_configuration_profile())
    # 1.4 mm was recorded on dev8, NOT a measurement of the earlier failed run.
    live = profiles.select(source, position, rack, 'independent-channel-1', liquid, 'home', None, 5)
    selected = live.select_height(D('1.4'))
    assert selected.mode == 'fixed' and selected.height_mm == D('1.2')
    args = selected.arguments()
    assert args['capacitiveLLD'][0] == args['liquidFollowing'][0] == args['submergeDepth'][0] == 0
    assert args['liquidHeight'][0] == 1.2
    for key in ('aspirateMode', 'capacitiveLLD', 'pressureLLD', 'liquidFollowing', 'touchOff'):
        assert type(args[key][0]) is int
    # Independent first-segment arithmetic from the installed tube definition.
    terminal_surface = (D('1.4') * D('26.4391') - 5) / D('26.4391')
    assert D('1.2') < terminal_surface < D('1.3')
    assert terminal_surface - 2 < 0  # Blind 2 mm following cannot fit here.
    assert live.select_height(D('.1')) is None
    assert live.select_height(D(7)).mode == 'capacitive'


def sdk_record_tokens(content, guid):
    """Decode the archive's counted strings, including its initial length byte."""
    codec = HamiltonNativeArchiveInteractor()
    codec.validate_checksum(content)
    offset = content.index(b'*HxPars,' + guid.encode())
    name, offset = codec.read_string(content, offset)
    assert name == 'HxPars,' + guid
    version, count = unpack_from('<HI', content, offset)
    assert version == 3
    offset += 6
    tokens = []
    for _ in range(count):
        token, offset = codec.read_string(content, offset)
        tokens.append(token)
    return tokens


def test_probe_native_record_is_sdk_detection_recipe_not_normal_zero_depth_draw():
    root = Path(__file__).parents[2]
    content = (root / 'src/culsma_driver_hamilton/instruments/pipetting/sdk/Channel_AdaptiveAspirate.stp').read_bytes()
    probe = sdk_record_tokens(content, '4025da5c_4ce7_4215_8284213055da5c3c')
    actual = sdk_record_tokens(content, '8a73d258_6ca0_436b_a63351b9d91b913a')
    # Numeric native field identities are cross-checked against the actual-draw
    # record's named HSL bindings. All 16 channel entries must agree.
    for field, binding, literal in (
        ('-534183924', 'l_arrVolumes[*1]', '0'),
        ('-534183933', 'l_arrAspMode[*1]', '2'),
        ('-534183926', 'l_arrSubmergeDepth[*1]', '-5'),
    ):
        assert Counter(actual[i+1] for i, t in enumerate(actual[:-1]) if t == '1' + field) == {binding: 16}
        assert Counter(probe[i+1] for i, t in enumerate(probe[:-1]) if t in ('3' + field, '5' + field)) == {literal: 16}
    for field in ('3LiquidFollowing', '3TouchOffMode'):
        assert Counter(probe[i+1] for i, t in enumerate(probe[:-1]) if t == field) == {'0': 16}
    # This verifies emitted settings, not physical absence of liquid movement.


def test_probe_fixed_height_is_not_the_actual_draw_height_binding():
    root = Path(__file__).parents[2]
    content = (root / 'src/culsma_driver_hamilton/instruments/pipetting/sdk/Channel_AdaptiveAspirate.stp').read_bytes()
    probe = sdk_record_tokens(content, '4025da5c_4ce7_4215_8284213055da5c3c')
    actual = sdk_record_tokens(content, '8a73d258_6ca0_436b_a63351b9d91b913a')
    # Pinned SDK detection recipe has a literal fixed-height field. The
    # calculated aspiration height is bound only to the later actual draw.
    assert Counter(probe[i+1] for i, t in enumerate(probe[:-1]) if t == '5-534183928') == {'5': 16}
    assert Counter(actual[i+1] for i, t in enumerate(actual[:-1]) if t == '1-534183928') == {'l_arrFixedHeight[*1]': 16}
    assert 'l_arrFixedHeight[*1]' not in probe


def test_tube_search_start_is_emitted_into_native_container_definition():
    from culsma_driver_hamilton.labware_profiles.catalogue import LabwareProfiles
    from culsma_driver_hamilton.labware_profiles.aspiration import container_record
    from culsma_driver_hamilton.labware_profiles.native import container_fields

    catalogue = LabwareProfiles()
    record = container_record(catalogue,
        r'UPMC\SMP_CAR_32_Blue_Adapters_Flip_Top_Tube\SMP_CAR_32_EPIL_A01_2.0mLTubes.rck')
    fields = container_fields(record)
    assert fields['LSHt'] == '40'
    assert fields['LS'] == '1'
    assert fields['BaseMM'] == '1'
    # This confirms serialization only; it is not an observation of the native
    # probe's actual start position or a substitute for the vendor comparison.


@pytest.mark.parametrize('library', ['Channel_Aspirate_002', 'Channel_AdaptiveAspirate'])
def test_final_draw_mode_and_following_have_distinct_native_bindings(library):
    root = Path(__file__).parents[2] / 'src/culsma_driver_hamilton/instruments/pipetting/sdk'
    tokens = sdk_record_tokens((root / (library + '.stp')).read_bytes(), '8a73d258_6ca0_436b_a63351b9d91b913a')
    for field, argument in [('1-534183933', 'l_arrAspMode'), ('1-534183919', 'l_arrCLLD'),
                            ('1LiquidFollowing', 'l_arrLiquidFollowing'), ('1-534183926', 'l_arrSubmergeDepth')]:
        assert Counter(tokens[i+1] for i, t in enumerate(tokens[:-1]) if t == field) == {argument + '[*1]': 16}
