"""Volume specifications have scope and provenance, not guessed percentages."""
from culsma_driver_hamilton.instruments.pipetting.tips.configuration import TipConfiguration
from culsma_driver_hamilton.instruments.pipetting.tips.ranges import TipVolumeResolver
from copy import deepcopy
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.instruments.pipetting.tips.models import VolumeRangeEvidence, VolumeRangeOrigin
from culsma_driver_hamilton.layout_models import HamiltonLayoutCatalogue
from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
from test_tip_selection import mixed_inputs, use_volume_profiles


def inputs():
    execution = use_volume_profiles(mixed_inputs()[2])
    return execution, {m.model_id: m for m in HamiltonLayoutCatalogue.models}


@pytest.mark.parametrize('low,high', [(0,1),(-1,1),(True,1),(1,False),(float('nan'),50),(1,float('inf')),(2,1)])
def test_invalid_ranges_are_not_defaulted(low, high):
    with pytest.raises(ValueError, match='Invalid volume range'):
        TipVolumeResolver().validate_bounds(dict(min_volume_uL=low, max_volume_uL=high), 'test')


def test_bounds_are_inclusive_and_missing_is_unknown():
    assert TipVolumeResolver().validate_bounds(dict(min_volume_uL=10, max_volume_uL=10), 'test') == (10,10)
    with pytest.raises(ValueError):
        TipVolumeResolver().validate_bounds({}, 'missing')


def test_all_registered_tip_models_have_scoped_published_ranges():
    repository = FileHamiltonHardwareProfileRepository()
    for model in HamiltonLayoutCatalogue.models:
        if model.tip_capacity_uL is None:
            continue
        ref = repository.reference(f'star_1000ul_core_{model.tip_capacity_uL}ul_volume', 1)
        rows = TipVolumeResolver().read_profile(asdict(ref), 'hamilton_star_1000ul', model.model_id)
        assert rows[0].origin == VolumeRangeOrigin.MANUFACTURER_CHANNEL
        assert rows[1].origin == VolumeRangeOrigin.MANUFACTURER_TIP
        assert all(r.profile == ref and r.location.startswith('https://') and r.locator for r in rows)


def test_published_tip_and_channel_ranges_are_intersected_without_mutation():
    execution, catalogue = inputs()
    original = deepcopy(execution)
    small, large = TipConfiguration().methods(execution, catalogue)
    assert (small.minimum_uL,small.maximum_uL) == (1,50)  # tip .5; STAR channel 1
    assert (large.minimum_uL,large.maximum_uL) == (10,300)
    assert [r.minimum_uL for r in small.range_evidence] == [1,0.5,1]
    assert execution == original
    execution['channel']['max_volume_uL'] = 100
    large = TipConfiguration().methods(execution, catalogue)[1]
    assert large.maximum_uL == 100
    assert large.range_evidence[-1].origin == VolumeRangeOrigin.STATION
    assert large.range_evidence[1].maximum_uL == 300


@pytest.mark.parametrize('change', ['missing_model','other_channel','other_tip','missing_profile','changed_hash','changed_revision','raw_override'])
def test_wrong_or_missing_specification_never_falls_back_to_ten(change):
    execution, catalogue = inputs()
    method = execution['tip_methods']['ST_L.rck']
    if change == 'missing_model': del execution['channel']['model']
    if change == 'other_channel': execution['channel']['model'] = 'hamilton_magpip'
    if change == 'other_tip': method['volume_profile'] = execution['tip_methods']['TIP_50ulF_L.rck']['volume_profile']
    if change == 'missing_profile': method['volume_profile']['id'] = 'absent'
    if change == 'changed_hash': method['volume_profile']['sha256'] = '0'*64
    if change == 'changed_revision': method['volume_profile']['revision'] = 99
    if change == 'raw_override': method['min_volume_uL'] = 5
    with pytest.raises(ValueError): TipConfiguration().methods(execution, catalogue)


def test_missing_citation_is_rejected():
    repository = FileHamiltonHardwareProfileRepository()
    ref = repository.reference('star_1000ul_core_300ul_volume', 1)
    with pytest.raises(ValueError, match=ref.id):
        TipVolumeResolver().read_evidence(dict(min_volume_uL=10, max_volume_uL=300), VolumeRangeOrigin.MANUFACTURER_TIP, ref)


class MethodRepository:
    """Explicit test calibration, never shipped as manufacturer evidence."""
    def __init__(self):
        self.store = FileHamiltonHardwareProfileRepository()
        self.ref = replace(self.store.reference('star_1000ul_core_300ul_volume', 1), id='test_method')
        self.record = dict(schema='hamilton_method_volume_v1', channel_model='hamilton_star_1000ul',
            tip_models=['ST_L.rck'], liquid_classes=['StandardVolume_Water_DispenseJet_Empty'],
            method_range=dict(min_volume_uL=25,max_volume_uL=200,
                source=dict(title='Synthetic calibration fixture',location='tests/test_tip_volume_ranges.py',locator='MethodRepository')))

    def read(self, ref):
        return deepcopy(self.record) if ref == self.ref else self.store.read(ref)


def test_optional_method_range_adds_a_cited_constraint_only_when_present():
    execution, _ = inputs()
    repository = MethodRepository()
    method = execution['tip_methods']['ST_L.rck']
    assert TipVolumeResolver().resolve(execution['channel'], 'ST_L.rck', method, 300)[:2] == (10,300)
    method['method_volume_profile'] = asdict(repository.ref)
    low, high, evidence = TipVolumeResolver(repository=repository).resolve(execution['channel'], 'ST_L.rck', method, 300)
    assert (low,high) == (25,200)
    tip = SimpleNamespace(range_evidence=evidence)
    TipVolumeResolver().validate_liquid_class(tip, method['liquid_class'])
    with pytest.raises(ValueError, match='Serum'):
        TipVolumeResolver().validate_liquid_class(tip, 'Serum')
    with pytest.raises(ValueError, match='Serum'):
        TipVolumeResolver(repository=repository).read_profile(asdict(repository.ref), 'hamilton_star_1000ul', 'ST_L.rck', method=True, liquid_class='Serum')


def test_intersection_equality_empty_intersection_and_capacity():
    row = VolumeRangeEvidence(VolumeRangeOrigin.STATION,10,300,'test','test','test')
    assert TipVolumeResolver().combine_bounds((row,), 10, 'test') == (10,10)
    assert TipVolumeResolver().combine_bounds((row,), 9, 'test') == (10,9)  # advisory floor never blocks
    with pytest.raises(ValueError): TipVolumeResolver().combine_bounds((), 50, 'test')


def test_legacy_configuration_remains_explicitly_unverified():
    execution = mixed_inputs()[2]
    catalogue = {m.model_id:m for m in HamiltonLayoutCatalogue.models}
    methods = TipConfiguration().methods(execution, catalogue)
    assert all(m.range_evidence[0].origin == VolumeRangeOrigin.LEGACY for m in methods)
    assert all(m.range_evidence[0].profile is None for m in methods)


def test_another_channel_can_use_its_own_specification_without_capacity_special_cases():
    repository = MethodRepository()
    # Synthetic capability demonstrates generic matching, not a shipping vendor specification.
    repository.record = dict(schema='hamilton_tip_volume_v1', channel_model='another_channel',
        tip_models=['another_tip'], channel_range=dict(min_volume_uL=0.35,max_volume_uL=750,
            source=dict(title='Synthetic fixture',location='tests/test_tip_volume_ranges.py',locator='alternate channel')),
        tip_range=dict(min_volume_uL=0.35,max_volume_uL=300,
            source=dict(title='Synthetic fixture',location='tests/test_tip_volume_ranges.py',locator='alternate tip')))
    rows = TipVolumeResolver(repository=repository).read_profile(asdict(repository.ref), 'another_channel', 'another_tip')
    assert TipVolumeResolver().combine_bounds(rows, 300, 'another_tip') == (0.35,300)


def test_later_material_binding_cannot_borrow_a_water_only_calibration(monkeypatch):
    from culsma_driver_hamilton.assembly import build_program_bundle_preparer
    from culsma_driver_hamilton.instruments.pipetting.tips import ranges
    program, layout, execution, bindings = mixed_inputs()
    use_volume_profiles(execution)
    repository = MethodRepository()
    execution['tip_methods']['ST_L.rck']['method_volume_profile'] = asdict(repository.ref)
    monkeypatch.setattr(ranges, 'FileHamiltonHardwareProfileRepository', lambda: repository)
    owner = build_program_bundle_preparer()
    # The explicitly bound water method is legal.
    owner.compile(program, layout, execution, bindings)
    program['transfers'][0]['aliquots'][0]['material_types'] = ['whole_blood']
    with pytest.raises(ValueError, match='Serum'):
        owner.compile(program, layout, execution, bindings)


def test_shipped_example_resolves_without_hand_entered_tip_bounds():
    import json
    from pathlib import Path
    execution = json.loads((Path(__file__).parents[1] / 'examples/automatic-tip-selection/execution-volume-profiles.json').read_text())
    catalogue = {m.model_id:m for m in HamiltonLayoutCatalogue.models}
    assert [(m.minimum_uL,m.maximum_uL) for m in TipConfiguration().methods(execution, catalogue)] == [(1,50),(10,300)]
