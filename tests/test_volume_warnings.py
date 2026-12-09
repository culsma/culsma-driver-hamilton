"""Below-range requests warn, retain volume, and execute in the local model."""
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.tips.selection import volume_range_warnings
from culsma_driver_hamilton.instruments.pipetting.planning import HamiltonTransferTranslator
from test_tip_selection import mixed_device, mixed_inputs, transfer_intent


@pytest.mark.parametrize('sourced', [False, True])
@pytest.mark.parametrize('only_large,volume,minimum,model', [
    (False,0.5,1,'TIP_50ulF_L.rck'), (True,5,10,'ST_L.rck')])
def test_below_minimum_survives_preview_compile_and_local_execution(tmp_path,sourced,only_large,volume,minimum,model):
    from culsma_driver_hamilton.instruments.pipetting.interactors import prepare_transfer
    from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
    device,backend,bindings = mixed_device(tmp_path,sourced_ranges=sourced,only_large=only_large)
    intent = transfer_intent('below-minimum',volume)
    preview = prepare_transfer(intent,device.configuration['execution'],
        HamiltonDeviceLayoutInteractor.project(device.configuration['layout']),bindings)
    warnings = volume_range_warnings(preview.payload.planning_context,preview.payload.strokes)
    assert len(warnings) == 1
    assert warnings[0]['recommended_minimum_uL'] == minimum
    prepared = device.prepare(intent,bindings)
    row, = prepared.report['tip_selections']
    warning, = prepared.report['warnings']
    assert row['volume_uL'] == volume and row['model'] == model
    assert row['volume_range']['minimum_policy'] == 'warning'
    assert warning['severity'] == 'warning' and warning['requested_volume_uL'] == volume
    if sourced:
        assert any(e['origin'].startswith('manufacturer_') for e in warning['evidence'])
    assert device.describe(prepared)['warnings'] == prepared.report['warnings']
    assert device.execute(prepared,'below-minimum-local')['outcome'] == 'completed'


@pytest.mark.parametrize('volume', [1,5,50,150,300])
def test_in_range_requests_do_not_warn(tmp_path,volume):
    device,_,bindings = mixed_device(tmp_path,sourced_ranges=True)
    prepared = device.prepare(transfer_intent('in-range',volume),bindings)
    assert prepared.report['warnings'] == []


def test_missing_small_model_stock_still_does_not_silently_substitute(tmp_path):
    device,_,bindings = mixed_device(tmp_path,sourced_ranges=True)
    device.tip_state.tip_positions = ['large_stock/1']
    with pytest.raises(ValueError,match='TIP_50ulF_L.rck has no available stock'):
        device.prepare(transfer_intent('missing-small',0.5),bindings)


def test_legacy_single_pool_warns_and_preserves_requested_volume():
    from processing_fixture import ProgramBundleFixture
    program,layout,execution,bindings = ProgramBundleFixture.inputs()
    execution['channel'].update(min_volume_uL=10,volume_resolution_uL=0.1)
    program['transfers'][0]['aliquots'][0]['volume_uL'] = 5
    before = deepcopy(program)
    result = build_program_bundle_preparer().prepare(program,layout,execution,bindings)
    assert program == before
    warning, = result['report']['warnings']
    assert warning['requested_volume_uL'] == 5
    assert warning['recommended_minimum_uL'] == 10


def test_split_strokes_below_advisory_minimum_warn_without_changing_total():
    program,layout,execution,bindings = mixed_inputs()
    # Explicit synthetic method setting, not a manufacturer fact.
    execution['tip_methods']['ST_L.rck']['min_volume_uL'] = 200
    program['transfers'][0]['aliquots'][0]['volume_uL'] = 350
    owner = build_program_bundle_preparer()
    compiled,_,_ = owner.compile(program,layout,execution,bindings)
    assert [s.volume_uL for s in compiled.plans[0].payload.strokes] == [175,175]
    assert len(owner.tip_selection_report(compiled)['warnings']) == 2


def test_warning_helper_preserves_snapshot_and_boundary_equality():
    context = SimpleNamespace(tip_capabilities=(), min_volume_uL=10,tip_resource_id='stock')
    stroke = SimpleNamespace(volume_uL=5,action_id='action',aliquot_index=0)
    assert volume_range_warnings(context,[stroke])[0]['severity'] == 'warning'
    stroke.volume_uL = 10
    assert volume_range_warnings(context,[stroke]) == []


@pytest.mark.parametrize('legacy', [False, True])
def test_recommendation_above_effective_capacity_still_allows_small_stroke(legacy):
    program,layout,execution,bindings = mixed_inputs()
    execution['channel']['min_volume_uL'] = 400
    if legacy:
        del execution['tip_methods']
        execution['tips']['available_positions'] = ['small_stock/1']
    program['transfers'][0]['aliquots'][0]['volume_uL'] = 5
    result = build_program_bundle_preparer().prepare(program,layout,execution,bindings)
    warning, = result['report']['warnings']
    assert warning['requested_volume_uL'] == 5
    assert warning['recommended_minimum_uL'] == 400


def test_os_profile_applicability_does_not_reject_advisory_minimum():
    from culsma_driver_hamilton.integrations.culsma_os.interactors.module_methods import HamiltonModuleMethodInteractor
    from culsma_os.device_manager.instruments.models import ModuleProfileError
    _,layout,execution,_ = mixed_inputs()
    execution['channel']['min_volume_uL'] = 10
    owner = SimpleNamespace(configuration={'layout':layout,'execution':execution},
        device_layout=SimpleNamespace(execute=lambda value: value['labware']))
    applicability = SimpleNamespace(operation='transfer',source_models=(),destination_models=(),
        tip_models=('TIP_50ulF_L.rck',),per_aspiration_volume_uL=SimpleNamespace(minimum=1,maximum=50))
    HamiltonModuleMethodInteractor.validate_applicability(owner,SimpleNamespace(kind='pipetting'),applicability)
    applicability.per_aspiration_volume_uL.maximum = 1001
    with pytest.raises(ModuleProfileError,match='HAM_PROFILE_VOLUME_RANGE_UNSUPPORTED'):
        HamiltonModuleMethodInteractor.validate_applicability(owner,SimpleNamespace(kind='pipetting'),applicability)


@pytest.mark.parametrize('volume',[0,-1,float('nan'),float('inf')])
def test_nonpositive_or_nonfinite_is_still_invalid(volume):
    with pytest.raises(ValueError,match='positive and finite'):
        HamiltonTransferTranslator().resolved_volume(volume,Decimal('0.1'),transfer_intent('invalid',volume))
