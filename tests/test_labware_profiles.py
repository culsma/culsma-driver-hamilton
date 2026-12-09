from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import AspirationMethodSelector
from copy import deepcopy
from hashlib import sha256
from pathlib import PureWindowsPath

import pytest

from culsma_driver_hamilton.labware_profiles.catalogue import LabwareProfiles, path_key
from culsma_driver_hamilton.labware_profiles.aspiration import vessel_geometry, nozzle_geometry, container_record
from culsma_driver_hamilton.labware_profiles.native import (
    scalar, polynomial, common_fields, container_fields, rack_fields, carrier_fields, cover_fields, encode,
)
from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from culsma_driver_hamilton.repositories.labware import BundledHamiltonLabwareRepository
from culsma_driver_hamilton.assembly import build_configuration_profile


def test_catalogue_closed_and_no_external_fallback(tmp_path):
    class Forbidden:
        def read(self, name):
            raise AssertionError('External catalogue was read')
    repo = BundledHamiltonLabwareRepository(Forbidden())
    profiles = repo.profiles
    assert len(profiles.records) == 57
    codec = HamiltonNativeArchiveInteractor()
    for identity, record in profiles.records.items():
        path = profiles.path(identity)
        raw = repo.read(path)
        codec.validate_checksum(raw)
        section, _ = codec.read_section(raw, 8)
        for key, value in section.fields:
            if key.endswith(('file', 'LabwareFile')):
                assert value.startswith('Culsma\\')
                assert repo.read(value)
            assert key not in ('3DModel', 'Bitmap', 'Image3D')
    with pytest.raises(ValueError, match='No product geometry'):
        repo.read('unregistered.rck')
    manifest = profiles.write(tmp_path)
    assert len(manifest) == 57
    assert all(sha256(tmp_path.joinpath(*PureWindowsPath(p).parts).read_bytes()).hexdigest() == h
               for p, h in manifest.items())


def test_legacy_hash_is_bound_to_specific_generated_geometry():
    profiles = LabwareProfiles()
    path = r'ML_STAR\ST_L.rck'
    old = profiles.index['legacy_aliases'][path]['sha256']
    generated = sha256(profiles.read(path)).hexdigest()
    assert profiles.matches(path, generated, old)
    assert not profiles.matches(path, '0' * 64, old)
    assert not profiles.matches(path, generated, '0' * 64)
    identity = profiles.identity(path)
    original = profiles.index['records'][identity]['sha256']
    profiles.index['records'][identity]['sha256'] = 'f' * 64
    assert not profiles.matches(path, generated, old)
    profiles.index['records'][identity]['sha256'] = original
    assert profiles.record(path)['kind'] == 'rack'
    profiles.require_model(path, 'ML_STAR/ST_L.rck')
    with pytest.raises(ValueError, match='does not match'):
        profiles.require_model(path, r'ML_STAR\HTF_L.rck')
    assert path_key('ML_STAR/ST_L.rck') == path_key(path)
    for path in ('../bad.rck', r'C:\bad.rck', '/bad.rck', 'file:stream'):
        with pytest.raises(ValueError):
            path_key(path)


def test_layout_export_and_snapshot_without_installed_geometry(monkeypatch, tmp_path):
    monkeypatch.setenv('CULSMA_HAMILTON_PRIVATE_LABWARE', str(tmp_path / 'absent'))
    monkeypatch.setenv('CULSMA_HAMILTON_LABWARE_ROOT', str(tmp_path / 'also-absent'))
    profile = build_configuration_profile()
    proposal = {'schema': 'hamilton_layout_proposal_v1', 'deck_model': 'STAR-54',
                'carriers': {'tips': {'model': 'CAR_5TIP', 'track': '10'},
                             'plates': {'model': 'CAR_HHS_3DWP', 'track': '29'}},
                'labware': {'B4': {'model': 'ST_L.rck', 'carrier': 'tips', 'site': '4'},
                            'E4': {'model': 'ABg_96_VB_DWP_2200ul', 'carrier': 'plates', 'site': '4'}}}
    exported = profile.exporter.execute(proposal)
    plate = next(p for p in exported.placements if p.name == 'E4')
    assert plate.z_mm == 178.5
    from culsma_driver_hamilton.interactors.layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor
    snapshot = HamiltonLayoutSnapshotInteractor(profile.exporter.archive, profile.exporter.repository)
    content = next(a.content for a in exported.artifacts if a.name == 'layout_generated.lay')
    configuration, objects = snapshot.from_content(content)
    assert snapshot.content(configuration) == content
    assert snapshot.match_definitions(configuration['definitions'], configuration['definitions'])
    bad = deepcopy(configuration['definitions'])
    bad[0]['sha256'] = '0' * 64
    assert not snapshot.match_definitions(bad, configuration['definitions'])


def test_profile_geometry_selects_original_low_volume_case():
    profiles = LabwareProfiles()
    tube = container_record(profiles, r'UPMC\SMP_CAR_32_Blue_Adapters_Flip_Top_Tube\SMP_CAR_32_EPIL_A01_2.0mLTubes.rck')
    nozzle = nozzle_geometry(container_record(profiles, r'ML_STAR\ST_L.rck'))
    vessel = vessel_geometry(tube, ['1'])
    geometry = Geometry.from_records(vessel, nozzle)
    limits = dict(grid_mm=.1, z_error_mm=.1, side_gap_mm=.1, bottom_gap_mm=.1,
                  max_height_mm=38.6, fixed={'min_immersion_mm': 0},
                  capacitive={'min_immersion_mm': .5, 'follow_depth_mm': 2, 'bottom_gap_mm': 1})
    low = AspirationMethodSelector().assess(geometry, limits, 40, 30, 'test').decision
    assert low.mode == 'fixed' and low.arguments()['liquidHeight'][0] == 0.2
    assert AspirationMethodSelector().assess(geometry, limits, 160, 30, 'test').decision.mode == 'capacitive'
    assert vessel['native_floor_mm'] == 0
    assert nozzle['outer_radius_mm'] == [['0', '0.2'], ['52', '3.4']]


def test_native_field_adapters_preserve_site_order_tip_offset_and_mounted_clearance():
    p = LabwareProfiles()
    rack = rack_fields(p.record(r'ML_STAR\ST_L.rck'), p.path)
    assert rack['Cntr.1.base'] == '-50.5'
    assert (rack['Rows'], rack['Columns'], rack['Dx'], rack['Dy']) == ('8', '12', '9', '9')
    carrier = carrier_fields(p.record(r'Cell Assays\CAR_HHS_3DWP.tml'), p.path)
    assert [carrier[f'Site.{i}.Z'] for i in range(1, 5)] == ['83', '78.5', '78.5', '78.5']
    before = container_fields(p.record(r'Cell Assays\ABg_96_VB_DWP_2200ul.ctr'))
    mounted = container_fields(p.record(r'Cell Assays\Culsma_TestA_X96_E3_clearance_r1.ctr'))
    assert float(mounted['Clearance']) - float(before['Clearance']) == 4.5
    assert mounted['Depth'] == before['Depth'] == '38.5'
    cover = cover_fields(p.record(r'Cell Assays\Lid.lid'))
    assert float(cover['Dim.Dx']) > 100
    assert common_fields(p.record(r'ML_STAR\ST_L.rck'))['Description'] == 'Culsma generated geometry'
    assert scalar(52.0) == '52'
    assert polynomial([26.4391, 0, 0]) == 'h*26.4391'
    assert polynomial([0, 21.8341, -1.0472]) == 'h*(0+h*(21.8341+h*(-1.0472)))'
    for value in (float('nan'), float('inf'), None):
        with pytest.raises(ValueError):
            scalar(value)
    bad = deepcopy(p.record(r'ML_STAR\ST_L.rck'))
    bad['kind'] = 'invalid'
    with pytest.raises(ValueError):
        encode(bad, p.path)


def test_filtered_50ul_rack_encodes_filter_tip_type_and_capacity():
    from culsma_driver_hamilton.layout_models import HamiltonLayoutCatalogue
    profiles = LabwareProfiles()
    model = next(m for m in HamiltonLayoutCatalogue.models if m.model_id == 'TIP_50ulF_L.rck')
    assert model.tip_capacity_uL == 50
    record = profiles.record(model.definition)
    assert record['interface_properties']['MlStarTipRack'] == 23
    assert record['interface_properties']['MlStarCore96TipRack'] == 23
    assert record['rack']['containers'][0]['base_mm'] == -40.9
    assert record['rack']['grid']['pitch_mm'] == [9, 9]
    assert profiles.record(r'ML_STAR\TIP_50ul_L.rck')['interface_properties']['MlStarTipRack'] == 22
