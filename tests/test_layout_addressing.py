from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonAddressing, HamiltonDeviceLayoutInteractor
from culsma_driver_hamilton.models import MethodPreparationError


def test_plate_subset_has_no_unmapped_tubes_and_preserves_native_numbering():
    model = HamiltonDeviceLayoutInteractor.models['Ham_DW_Rgt_96_L']
    mapping = {'B1': '2', 'D1': '4'}
    assert list(HamiltonAddressing.liquid_positions(model, mapping)) == [
        ('B1', 'well'), ('D1', 'well')]
    assert list(HamiltonAddressing.liquid_positions(model, {})) == []
    binding = SimpleNamespace(labware='p', well='B1', carrier_position='B1')
    assert HamiltonAddressing.resolve({'p': mapping}, binding) == '2'
    for name in ('A1', '1', '2'):
        with pytest.raises(MethodPreparationError, match=name):
            HamiltonAddressing.native_position({'p': mapping}, 'p', name, model=model.model_id)


def test_native_bundle_addresses_require_real_model_positions():
    model = 'ABg_96_VB_DWP_2200ul'
    assert HamiltonAddressing.native_position({}, 'p', 'E1', model=model) == 'E1'
    with pytest.raises(MethodPreparationError):
        HamiltonAddressing.native_position({}, 'p', 'A13', model=model)


def test_each_installed_labware_definition_declares_its_role():
    for model in HamiltonDeviceLayoutInteractor.models.values():
        if model.category == 'labware':
            assert model.labware_kind in {'plate', 'tube', 'tips', 'reservoir'}


def test_device_revision_excludes_obsolete_execution_and_program_keys():
    from processing_fixture import ProgramBundleFixture
    from culsma_driver_hamilton.interactors.device_setup_interactor import HamiltonDeviceSetupInteractor

    _, layout, execution, _ = ProgramBundleFixture.inputs()
    config = dict(schema='culsma_hamilton_device_v1', device_id='offline', mode='simulation',
                  layout=layout, execution=execution, well_positions={})
    old = dict(config, bindings={'entry.s0::alloc': {'labware':'removed_plate','well':'1'}},
               execution_strategy='stepwise')
    setup = HamiltonDeviceSetupInteractor(None)
    assert setup.validate(old) == setup.validate(config)
    assert setup.configuration_revision(old) == setup.configuration_revision(config)
    assert 'bindings' in old and 'execution_strategy' in old
