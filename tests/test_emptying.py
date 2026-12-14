"""Reproduce E1/C3 command selection. Calibration values here are synthetic."""
from dataclasses import replace
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.assembly import build_configuration_profile, build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.aspiration.emptying import EmptyingMethods
from culsma_driver_hamilton.instruments.pipetting.aspiration.preflight import HamiltonAspirationPreflightInteractor
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.simulation.aspiration import verify_aspiration
from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor
from culsma_driver_hamilton.simulation.models import SimulationCompatibilityProfile, SimulationError
from processing_fixture import ProgramBundleFixture
from test_tip_selection import transfer_intent

PLATE = 'ABg_96_VB_DWP_2200ul'
TIP = 'STF_L.rck'
LIQUID = 'StandardVolumeFilter_Water_DispenseJet_Empty'
CHANNEL = 'independent-channel-1'
FIXED = dict(container_model=PLATE, tip_model=TIP, liquid_class=LIQUID, support='home',
             basis='synthetic unit test only', positioning='fixed', height_mm=.4)
TOUCH = dict(FIXED, positioning='touch_off', contact_height_mm=.1, lift_mm=.2)
del TOUCH['height_mm']


def inputs(before, methods=()):
    program, layout, execution, bindings = ProgramBundleFixture.inputs()
    layout['carriers']['deep'] = dict(model='CAR_HHS_3DWP', track='29')
    layout['labware']['source'] = dict(model=PLATE, carrier='deep', site='4')
    layout['labware']['tips']['model'] = TIP
    bindings[0]['position'] = 'E1' if before == 130 else 'E2'
    execution['channel']['id'] = CHANNEL
    execution['liquid_class'] = LIQUID
    execution['capacities_uL']['source'] = 2200
    execution['pipetting']['monitoring'] = dict(liquid_level='capacitive', aspiration='disabled', submerge_depth_mm=2)
    if methods:
        execution['pipetting']['emptying_methods'] = list(methods)
    program['material_snapshots'] = [dict(resolved_source=before, resolved_target=0),
                                     dict(resolved_source=before-130, resolved_target=130)]
    program['transfers'][0]['aliquots'][0]['volume_uL'] = 130
    config = dict(layout=layout, execution=execution, processing={'magnet': {
        'module_id':'magnet', 'kind':'passive_rack', 'execution':'local_model_only', 'labware':['source']}})
    profiles = HamiltonAspirationPreflightInteractor(config, build_configuration_profile())
    return program, layout, execution, bindings, profiles


def preview(data):
    program, _, _, bindings, profiles = data
    intent = transfer_intent('transfer_1', 130)
    refs = (intent.aliquots[0].source, intent.target)
    positions = [SimpleNamespace(reference=ref, labware=b['labware'], well=b['position'])
                 for ref, b in zip(refs, bindings)]
    inventory = [SimpleNamespace(reference=ref, volume_uL=program['material_snapshots'][0][ref.container_id])
                 for ref in refs]
    return profiles.assess_transfer(intent, positions, inventory)[0]


def compile_transfer(data):
    program, layout, execution, bindings, profiles = data
    selector = StrokeSelection(profiles, {'transfer_1': program['material_snapshots'][0]})
    result, _, _ = build_program_bundle_preparer().compile(program, layout, execution, bindings, aspiration=selector)
    return result


def test_e1_follows_the_liquid_instead_of_fixed_zero_and_e2_is_unchanged():
    data = inputs(130)
    check = preview(data)
    assert check['aspiration_strategy'] == dict(mode='aspirate_all', selection='hamilton')
    assert check['fixed_height_mm'] is None and not check['emptying']['volume_measured']
    assert 'geometric_residual_uL' not in check['emptying']
    action, = [a for a in compile_transfer(data).fragments[0].actions if a.native_action == 'aspirate']
    args = {a.name: a.value for a in action.arguments}
    assert (args['aspirateMode'], args['capacitiveLLD'], args['liquidFollowing']) == (2,1,1)
    assert args['submergeDepth'] > 0 and args['touchOff'] == 0
    for methods in ([], [TOUCH]):
        data = inputs(155, methods)
        check = preview(data)
        assert check['after_uL'] == 25 and check['fixed_height_mm'] == .9 and 'emptying' not in check
        action, = [a for a in compile_transfer(data).fragments[0].actions if a.native_action == 'aspirate']
        params = {a.name: a.value for a in action.arguments}
        assert (params['aspirateMode'], params['liquidHeight'], params['touchOff']) == (0, .9, 0)


@pytest.mark.parametrize('method,height,lift', [(FIXED, .4, 0), (TOUCH, .3, .2)])
def test_preflight_hsl_and_receipt_agree_without_changing_volume(method, height, lift):
    data = inputs(130, [method])
    check = preview(data)
    assert check['fixed_height_mm'] == height and check['after_uL'] == 0
    assert check['emptying']['geometric_residual_uL'] == pytest.approx(25.5176 * height)
    assert not check['emptying']['volume_measured']
    result = compile_transfer(data)
    contract = json.loads(next(a.content for a in result.artifacts if a.name == 'pipetting-monitoring.json'))
    entry, = [a for a in contract['actions'] if a['action'] == 'aspirate']
    assert entry['emptying'] == check['emptying']
    profile = SimulationCompatibilityProfile('test', 1, '10', '300', '0.1', '300', (LIQUID,), ('2.5',), ('5',),
        aspiration_methods=tuple(data[-1].simulation_rules(['source'], ['tips'])))
    decoded = HamiltonMethodDecodeInteractor().decode(result.artifacts, result.entrypoint, profile)
    draw, = [a for a in decoded.actions if a.kind == 'aspirate']
    params = dict(draw.parameters)
    assert Decimal(draw.volume_uL) == 130
    assert Decimal(params['aspirateMode']) == 2 and Decimal(params['liquidHeight']) == Decimal(str(height))
    assert Decimal(params['touchOff']) == int(bool(lift))
    assert Decimal(params['aspPosAboveTouch']) == Decimal(str(lift))
    state = SimpleNamespace(plate_locations={}, tip_identity='tips/1')
    verify_aspiration(draw, state, profile, Decimal(130), Decimal(130))
    changed = replace(draw, parameters=tuple((k, '0' if k == 'liquidHeight' else v)
                                             for k, v in draw.parameters))
    with pytest.raises(SimulationError, match='HAM_LOCAL_ASPIRATION_METHOD_MISMATCH'):
        verify_aspiration(changed, state, profile, Decimal(130), Decimal(130))


def test_mounted_clearance_requires_its_own_method_and_live_table_preserves_lift():
    profiles = inputs(130, [TOUCH])[-1]
    args = ('source', 'C3', 'tips', CHANNEL, LIQUID)
    selected = profiles.select(*args, 'magnet', 130, 130)
    assert selected.follow_to_bottom and not selected.touch
    mounted = profiles.select(*args, 'magnet', None, 130)
    assert next(b.decision for b in mounted.bands if b.contains(Decimal(130))) == selected
    profiles = inputs(130, [TOUCH, dict(FIXED, support='magnet')])[-1]
    assert profiles.select(*args, 'magnet', 130, 130).height_mm == Decimal('.4')
    live = profiles.select(*args, 'home', None, 130)
    band, = [b for b in live.bands if b.contains(Decimal(130))]
    assert band.decision == profiles.select(*args, 'home', 130, 130)
    assert band.decision.arguments()['aspPosAboveTouch'][0] == .2
    assert not next(b for b in live.bands if b.contains(Decimal(155))).decision.touch


@pytest.mark.parametrize('methods', [[dict(TOUCH, lift_mm=0)], [dict(FIXED, height_mm=True)],
    [dict(FIXED, height_mm=float('nan'))], [dict(TOUCH, basis='')], [FIXED, TOUCH]])
def test_invalid_or_ambiguous_calibration_is_reported(methods):
    with pytest.raises(MethodPreparationError, match='emptying method'):
        EmptyingMethods(dict(emptying_methods=methods))


@pytest.mark.parametrize('method', [dict(FIXED, max_residual_uL=5), dict(FIXED, height_mm=12),
                                     dict(TOUCH, lift_mm=.11), dict(TOUCH, lift_mm=.15, contact_height_mm=.15)])
def test_the_selected_method_must_fit_the_grid_liquid_and_residual_budget(method):
    data = inputs(130, [method])
    assert preview(data)['status'] == 'incompatible'
    with pytest.raises(MethodPreparationError):
        compile_transfer(data)


@pytest.mark.parametrize('methods', [[], [TOUCH]])
def test_saved_station_preview_matches_device_preparation(tmp_path, methods):
    pytest.importorskip('culsma_os')
    from culsma_driver_hamilton.integrations.culsma_os.interactors.configuration_snapshot import (
        HamiltonConfigurationSnapshotInteractor,
    )
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from culsma_driver_hamilton.interactors.device_setup_interactor import HamiltonDeviceSetupInteractor
    from culsma_driver_hamilton.repositories.device_setup import FileHamiltonDeviceSetupRepository

    _, layout, execution, _, _ = inputs(130, methods)
    config = dict(schema='culsma_hamilton_device_v1', device_id='test', mode='simulation',
                  layout=layout, execution=execution, bindings={}, well_positions={'source': {'E1': 'E1'}})
    path = tmp_path / 'station.json'
    path.write_text(json.dumps(config))
    snapshots = HamiltonConfigurationSnapshotInteractor()
    revision = snapshots.execute(path).configuration_revision
    assessor = snapshots.transfer_assessor(path, revision)
    profile = build_configuration_profile()
    loaded = HamiltonDeviceSetupInteractor(FileHamiltonDeviceSetupRepository(), profile).execute(path)
    validations = []
    device = HamiltonDeviceExecutionInteractor(build_program_bundle_preparer(), loaded,
                                               SimpleNamespace(validate=validations.append), layout_profile=profile)
    intent = transfer_intent('transfer_1', 130)
    locations = [(intent.aliquots[0].source, 'source', 'E1', 130), (intent.target, 'target', '1', 0)]
    bindings = tuple(SimpleNamespace(reference=ref, allocation_step_id=f'alloc_{ref.container_id}',
                                     labware=rack, well=well, capacity_uL=2000, carrier_position=None)
                     for ref, rack, well, _ in locations)
    inventory = tuple(SimpleNamespace(reference=ref, volume_uL=amount) for ref, _, _, amount in locations)
    check, = assessor.assess_transfer(intent, bindings, inventory)
    prepared = device.prepare(intent, bindings, expected_material=inventory)
    assert validations == [prepared]
    manifest = json.loads(next(a.content for a in prepared.artifacts if a.name == 'pipetting-monitoring.json'))
    draw, = [a for a in manifest['actions'] if a['action'] == 'aspirate']
    if not methods:
        assert check['fixed_height_mm'] is None
        assert draw['liquid_level'] == 'capacitive' and draw['aspiration_mode'] == 'aspirate_all'
        assert draw['liquid_height_mm'] is None
        assert draw['emptying'] == check['emptying']
        return
    assert draw['liquid_height_mm'] == check['fixed_height_mm'] == .3
    assert draw['emptying'] == check['emptying']
    assert draw['emptying']['lift_mm'] == .2


def test_unqualified_zero_is_still_refused_when_detection_is_ineligible():
    from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry
    profiles = inputs(130)[-1]
    record = profiles.resolve('source', 'tips', CHANNEL, LIQUID, 'home')
    geometry = Geometry.from_records(record['container'], record['tip'])
    limits = record['limits']
    for restricted in (dict(limits, capacitive={}),
                       dict(limits, capacitive=dict(limits['capacitive'], min_detect_ul=200))):
        result = profiles.selector.assess(geometry, restricted, 130, 130, 'fixture')
        assert result.decision is None and 'emptying clearance' in result.fixed_reason
    # The same guard still applies if the initial depth itself is insufficient.
    low = profiles.selector.assess(geometry, limits, 5, 5, 'fixture')
    assert low.decision is None and 'starting surface' in low.automatic_reason
    assert 'emptying clearance' in low.fixed_reason


def test_native_emptying_never_replaces_a_geometric_floor_or_explicit_calibration():
    from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry
    profiles = inputs(130)[-1]
    record = profiles.resolve('source', 'tips', CHANNEL, LIQUID, 'home')
    geometry = Geometry.from_records(record['container'], record['tip'])
    limits = record['limits']
    for g, settings in ((replace(geometry, native_floor=Decimal('.4')), limits),
                        (geometry, dict(limits, fixed=dict(limits['fixed'], height_mm=.4)))):
        decision = profiles.selector.select(g, settings, 130, 130, 'fixture')
        assert not decision.uses_following and decision.height_mm == Decimal('.4')
    assert profiles.selector.select(geometry, limits, 129, 130, 'fixture') is None
