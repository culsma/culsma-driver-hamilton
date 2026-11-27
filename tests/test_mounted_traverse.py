from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.assembly import build_transfer_compiler
from culsma_driver_hamilton.compilation_artifacts import validate_compilation_result
from culsma_driver_hamilton.compilation_models import HamiltonHslProfile
from culsma_driver_hamilton.interactors.hardware_resolution_interactor import HamiltonHardwareResolutionInteractor
from culsma_driver_hamilton.interactors.execution_batch_interactor import HamiltonExecutionBatchInteractor
from culsma_driver_hamilton.interactors.passive_magnet_method_interactor import HamiltonPassiveMagnetMethodInteractor
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.operations import ResolvedContainerRef, TransferAliquot, TransferIntent
from culsma_driver_hamilton.operations.pipetting.catalog import method_libraries
from culsma_driver_hamilton.pipette_traverse import PipetteTraverse, mounted_route_evidence, wire_field_values
from culsma_driver_hamilton.operations.pipetting.traverse import MountedTravel
from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
from culsma_driver_hamilton.transfer_models import HamiltonContainerBinding, HamiltonDeviceContext, HamiltonLiquidPosition
from tools.import_sdk_pipetting import sdk_section


@pytest.fixture
def installation():
    profiles = FileHamiltonHardwareProfileRepository()
    return SimpleNamespace(installation_id='x96-e3-20261117', home='DWP96_E4', endpoint='DWP96_E3',
                           origin_mm=(691.75, 272.55, 205.7), profile=profiles.reference('ariumlab_x96plt', 2),
                           handoff_bundle_sha256=None, plate_model='ABg_96_VB_DWP_2200ul',
                           support_model='Ariumlab_X_96PLT'), profiles


def test_local_station_selection(installation):
    station, profiles = installation
    cfg = {'hardware_profiles': {'installations': {station.installation_id: {
        'reference_origins_mm': {station.endpoint: [691.75, 272.55, 182.7]}}}}}
    travel = HamiltonHardwareResolutionInteractor(profiles).mounted_travel(station, cfg)
    assert travel == MountedTravel(182.7, 205.7, 25, 42.5, 10)
    assert travel.required_height(True) == PipetteTraverse(260.2, 260.2)
    assert travel.required_height(False) is None
    assert station.origin_mm[2] == 205.7
    station.support_model = 'other'
    assert MountedTravel.from_installation(station, 182.7, 42.5) is None


def test_changed_geometries_and_release():
    travel = MountedTravel(182.7, 205.7, 25, 42.5, 10)
    height = PipetteTraverse(260.2, 260.2)
    assert travel.step_heights(['home', 'on', 'home_again'], {'on'}, {}) == {'on': height}
    assert replace(travel, planning_lift_mm=27).required_height(True) == PipetteTraverse(262.2, 262.2)
    assert replace(travel, physical_plate_z_mm=213.1).required_height(True) == PipetteTraverse(265.6, 265.6)
    assert replace(travel, plate_height_mm=43.01).required_height(True) == PipetteTraverse(260.8, 260.8)
    assert replace(travel, planning_lift_mm=65).required_height(False) == PipetteTraverse(257.7, 257.7)
    assert travel.step_heights(['on'], {'on'}, {'on': PipetteTraverse(245, 265)})['on'] == PipetteTraverse(260.2, 265)
    with pytest.raises(MethodPreparationError):
        replace(travel, physical_plate_z_mm=175)


@pytest.mark.parametrize(('heights', 'source_site'), [
    (PipetteTraverse(260.2, 260.2), 'DWP96_E4'),
    (PipetteTraverse(260.2, 260.2), 'Tubes'),
    (PipetteTraverse(259, 261.1), 'DWP96_E4'),
    (None, 'DWP96_E4'),
])
def test_compiled_and_remapped_batch_route(heights, source_site):
    src, dst = ResolvedContainerRef('test::source'), ResolvedContainerRef('test::receiver')
    bindings = (HamiltonContainerBinding(src, HamiltonLiquidPosition(source_site, 'F5' if source_site == 'DWP96_E4' else '7')),
                HamiltonContainerBinding(dst, HamiltonLiquidPosition('Tubes', '17')))
    context = HamiltonDeviceContext('test', bindings, 'ch1', 1, 300, 'Water', 'tips', 1, volume_resolution_uL=0.1)
    layout = b'test-only layout'
    profile = HamiltonHslProfile('test', 'ch1', 1, MethodArtifact('test.lay', 'application/octet-stream', layout,
                                sha256(layout).hexdigest()), 'tips', (HamiltonLiquidPosition('B5', '81'),),
                                HamiltonLiquidPosition('Waste', '1'), 2.5, 5, 2, 1)
    compiler = build_transfer_compiler()
    profile = replace(profile, pipette_traverse=heights)
    # An older per-step minimum cannot lower the travel floor on the E3 installation.
    legacy = {'exit': PipetteTraverse(245, 245)} if heights and source_site == 'DWP96_E4' else None
    result = compiler.compile((TransferIntent('exit', dst, (TransferAliquot(src, 150),)),), context,
                              profile, traverses=legacy)
    validate_compilation_result(result)
    fragment, = result.fragments
    method = SimpleNamespace(mounted=SimpleNamespace(home='DWP96_E4'), endpoint='DWP96_E3')
    remapped = HamiltonPassiveMagnetMethodInteractor.transfer_fragment(method, fragment, 'DWP96_E4')
    batch = HamiltonExecutionBatchInteractor(SimpleNamespace(preparer=SimpleNamespace(compiler=compiler)))
    _, _, entries = method_libraries(result.artifacts)
    _, body = batch.transfer_fragment(remapped, entries, profile)
    expected = 'source0.Add("DWP96_E3","F5");' if source_site == 'DWP96_E4' else 'source0.Add("Tubes","7");'
    assert expected in body
    for lines in (result.artifacts[0].content.decode().splitlines(), body):
        commands = [line for line in lines if 'CulsmaPipetting::' in line and 'Prep_Initialize' not in line]
        assert len(commands) == (7 if heights else 4)
        if heights:
            for i, (symbol, z, native) in enumerate((
                ('source0', heights.begin_min_tip_z_mm, 'Channel_Aspirate'),
                ('target0', max(vars(heights).values()), 'Channel_Dispense'),
                ('waste0', heights.end_min_tip_z_mm, 'Channel_TipOrNeedleEject'),
            )):
                assert commands[1+2*i] == f'CulsmaPipetting::MountedTraverse(ML_STAR, {symbol}, {z});'
                assert native in commands[2+2*i]


def test_native_action_and_profile_bounds():
    height = PipetteTraverse(260.2, 260.2)
    height.validate_vantage_channel(1)
    assert height.approach('tip_pickup', 0) == []
    assert 'waste2, 260.2' in height.approach('tip_eject', 2)[0]
    for channel, z in [(2, 260.2), (1, 244.9), (1, 350.1)]:
        with pytest.raises(MethodPreparationError):
            PipetteTraverse(z, z).validate_vantage_channel(channel)


def test_imported_binding_and_travel_fields():
    from culsma_driver_hamilton.operations.pipetting.catalog import SdkPipettingCatalog
    files = {a.name: a.content for a in SdkPipettingCatalog().load()}
    native = sdk_section(files['pipetting_sdk/MountedTraverse.stp'], 'e9d1ea3b_d2ab_41b4_a25e9d1bea2c5972')
    assert b'l_strFWCommand' in native
    source = files['pipetting_sdk/MountedTraverse.hsl']
    assert b'&th" + zField + "&zp" + zField' in source
    assert b'DevGetLabwarePositionEx' in source and b'ErrRaise' in source


@pytest.fixture
def trace():
    fields = 'tm1 0&xp07821 00000&yp2210 0000&'
    lines = []
    for i, cmd in enumerate(('DA', 'DD', 'TR')):
        lines.extend([f'A1PMDNid{2*i}{fields}th2602&zp2602 0000&', f'A1PMDNid{2*i}er0',
                      f'A1PM{cmd}id{2*i+1}{fields}th2450&te2450&', f'A1PM{cmd}id{2*i+1}er0'])
    return lines


def test_acknowledged_travel_before_eject(trace):
    result = mounted_route_evidence(trace, PipetteTraverse(260.2, 260.2), 1, 3, 5)
    assert result['TR'] == dict(move_id=4, command_id=5, traverse_mm=260.2, target_z_mm=260.2)


@pytest.mark.parametrize(('index', 'old', 'new'), [
    (8, 'th2602', 'th2450'), (8, 'zp2602', 'zp2450'), (8, 'xp07821', 'xp08888'),
    (9, 'er0', 'er30'), (9, 'id4', 'id8'), (8, 'tm1 0', 'tm1 1'),
])
def test_reject_missing_travel_or_ack(trace, index, old, new):
    trace[index] = trace[index].replace(old, new)
    with pytest.raises(ValueError):
        mounted_route_evidence(trace, PipetteTraverse(260.2, 260.2), 1, 3, 5)


def test_wire_fields_with_full_or_abbreviated_arrays():
    assert wire_field_values("tm1 0 0xp07821 00000&yp2210 0000&", "xp") == [7821, 0]
    for fields in ["", "th1234&th2602&", "th2.5&"]:
        with pytest.raises(ValueError):
            wire_field_values(fields, "th")
