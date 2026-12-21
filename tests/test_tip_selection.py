"""Capacity selection preserves actions across arbitrary installed rack identities."""
from culsma_driver_hamilton.instruments.pipetting.tips.lifecycle import TipLifecycle
from culsma_driver_hamilton.instruments.pipetting.tips.configuration import TipConfiguration
from culsma_driver_hamilton.instruments.pipetting.tips.selection import TipSelector
from copy import deepcopy
from dataclasses import replace

import pytest

from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.tips.models import TipCapability
from culsma_driver_hamilton.operations import DriverPlanningError
from processing_fixture import ProgramBundleFixture


def mixed_inputs(names=('small_stock', 'large_stock')):
    program, layout, execution, bindings = ProgramBundleFixture.inputs()
    small, large = names
    del layout['labware']['tips']
    layout['labware'][small] = dict(model='TIP_50ulF_L.rck', carrier='tip_carrier', site='1')
    layout['labware'][large] = dict(model='ST_L.rck', carrier='tip_carrier', site='2')
    execution['tips'] = dict(labware=small, available_positions=[
        *(f'{small}/{i}' for i in range(1, 10)), *(f'{large}/{i}' for i in range(1, 10))])
    execution['channel'].update(min_volume_uL=1, max_volume_uL=1000)
    execution['tip_methods'] = {
        'TIP_50ulF_L.rck': dict(min_volume_uL=1, max_volume_uL=50,
                              liquid_class='Tip_50ulFilter_Water_DispenseJet_Empty'),
        'ST_L.rck': dict(min_volume_uL=10, max_volume_uL=300,
                        liquid_class='StandardVolume_Water_DispenseJet_Empty'),
    }
    execution['pipetting']['mix_with_dispense_tip'] = True
    return program, layout, execution, bindings


def use_volume_profiles(execution):
    from dataclasses import asdict
    from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
    repository = FileHamiltonHardwareProfileRepository()
    execution['channel']['model'] = 'hamilton_star_1000ul'
    for model, capacity in [('TIP_50ulF_L.rck', 50), ('ST_L.rck', 300)]:
        execution['tip_methods'][model] = {
            'liquid_class': execution['tip_methods'][model]['liquid_class'],
            'volume_profile': asdict(repository.reference(f'star_1000ul_core_{capacity}ul_volume', 1))}
    return execution


@pytest.mark.parametrize('names,sites', [(('small_stock', 'large_stock'), ('5', '2')),
                                      (('other_small', 'other_filter'), ('3', '4'))])
def test_filter_300ul_tip_switches_by_model_at_configured_sites(names, sites):
    program, layout, execution, bindings = mixed_inputs(names)
    use_volume_profiles(execution)
    small, large = names
    layout['labware'][small]['site'] = sites[0]
    layout['labware'][large].update(model='STF_L.rck', site=sites[1])
    method = execution['tip_methods'].pop('ST_L.rck')
    method['liquid_class'] = 'StandardVolumeFilter_Water_DispenseJet_Empty'
    execution['tip_methods']['STF_L.rck'] = method
    template = program['transfers'][0]
    program['transfers'] = []
    for index, volume in enumerate((5, 150, 5)):
        transfer = deepcopy(template)
        transfer['step_id'] = f'filtered-{index}'
        transfer['aliquots'][0]['volume_uL'] = volume
        program['transfers'].append(transfer)
    owner = build_program_bundle_preparer()
    result, _, _ = owner.compile(program, layout, execution, bindings)
    strokes = [s for plan in result.plans for s in plan.payload.strokes]
    assert [s.volume_uL for s in strokes] == [5, 150, 5]
    assert [s.pickup for s in strokes] == [True, True, True]
    report = owner.tip_selection_report(result)
    assert [r['rack'] for r in report['tip_selections']] == [small, large, small]
    assert [r['model'] for r in report['tip_selections']] == ['TIP_50ulF_L.rck', 'STF_L.rck', 'TIP_50ulF_L.rck']
    assert report['tip_selections'][1]['liquid_class'] == 'StandardVolumeFilter_Water_DispenseJet_Empty'


@pytest.mark.parametrize('support', ['deck', 'Ariumlab_X_96PLT'])
def test_filter_300ul_clearance_matches_native_tip_geometry(support):
    from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
    from culsma_driver_hamilton.labware_profiles.catalogue import LabwareProfiles
    from culsma_driver_hamilton.labware_profiles.aspiration import container_record
    repository = FileHamiltonHardwareProfileRepository()
    geometry = LabwareProfiles()
    standard = container_record(geometry, r'ML_STAR\ST_L.rck')
    filtered = container_record(geometry, r'ML_STAR\STF_L.rck')
    assert filtered == standard
    assert filtered['container']['depth_mm'] == 60
    profile = repository.read(repository.select('clearance',
        plate_model='ABg_96_VB_DWP_2200ul', support_model=support,
        tip_model='STF_L.rck', native_tip_depth_mm=60))
    original = repository.read(repository.select('clearance',
        plate_model='ABg_96_VB_DWP_2200ul', support_model=support,
        tip_model='ST_L.rck', native_tip_depth_mm=60))
    for key in ('rack_path', 'rack_sha256', 'container_sha256'):
        assert profile[key] == original[key]


@pytest.mark.parametrize('volume,capacity', [(5,50),(50,50),(50.1,300),(150,300),(300,300),(400,1000)])
def test_selects_smallest_supported_capacity(volume, capacity):
    tips = tuple(TipCapability(i, f'rack-{i}', f'model-{i}', cap, 1, cap, 'method')
                 for i, cap in enumerate((1000, 50, 300)))
    assert TipSelector().select(tips, (), volume).capacity_uL == capacity
    with pytest.raises(ValueError, match='model-1 has no available stock'):
        TipSelector().select(tips, (1,), 5)
    assert TipSelector().select(tips, (1,), 5, held_index=1).index == 1
    with pytest.raises(ValueError):
        TipSelector().select(tips, (0, 1, 2), volume)


@pytest.mark.parametrize('names', [('small_stock','large_stock'), ('another_station_rack','arbitrary_rack')])
@pytest.mark.parametrize('range_source', ['legacy', 'manufacturer'])
def test_complete_native_method_switches_models_and_keeps_five_150ul_mixes(names, range_source):
    program, layout, execution, bindings = mixed_inputs(names)
    if range_source == 'manufacturer':
        use_volume_profiles(execution)
    template = program['transfers'][0]
    template['aliquots'][0]['volume_uL'] = 5
    for i in range(5):
        mix = deepcopy(template)
        mix.update(step_id=f'mix-{i}', self_transfer_policy='pipette_mix')
        mix['aliquots'][0].update(source=deepcopy(mix['target']), volume_uL=150)
        program['transfers'].append(mix)
    final = deepcopy(template)
    final['step_id'] = 'small_again'
    program['transfers'].append(final)
    original = deepcopy(program)
    owner = build_program_bundle_preparer()
    result, _, _ = owner.compile(program, layout, execution, bindings)
    assert program == original
    strokes = [s for p in result.plans for s in p.payload.strokes]
    assert [s.volume_uL for s in strokes] == [5,150,150,150,150,150,5]
    assert [s.pickup for s in strokes] == [True,True,False,False,False,False,True]
    assert [s.eject for s in strokes] == [True,False,False,False,False,True,True]
    report = owner.tip_selection_report(result)
    assert report['tip_resource_requirements'] == {names[0]:2, names[1]:1}
    assert report['resource_step_ids'] == {
        names[0]: [template['step_id'], 'small_again'], names[1]: ['mix-0']}
    assert [row['rack'] for row in report['tip_selections']] == [names[0], *[names[1]]*5, names[0]]
    if range_source == 'manufacturer':
        import json
        assert 'manufacturer_tip' in json.dumps(report)
        assert report['tip_selections'][1]['volume_range']['minimum_uL'] == 10
        assert report['tip_selections'][1]['volume_range']['evidence'][0]['profile']['revision'] == 1
    native = [a for f in result.fragments for a in f.actions if a.native_action == 'aspirate']
    assert [a.stroke.volume_uL for a in native] == [5,150,5]
    assert [len(a.source_members) for a in native] == [0,5,0]
    assert {a.name:a.value for a in native[1].arguments}['mixCycles'] == 5
    for action in native:
        assert {a.name:a.value for a in action.arguments}['liquidClass'] == action.stroke.liquid_class


def test_configured_capabilities_validate_method_ranges_and_do_not_mutate_configuration():
    program, layout, execution, bindings = mixed_inputs()
    from culsma_driver_hamilton.layout_models import HamiltonLayoutCatalogue
    from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
    catalogue = {m.model_id:m for m in HamiltonLayoutCatalogue.models}
    addresses = HamiltonTipInventoryInteractor().addresses(execution['tips'])
    original = deepcopy(execution)
    result = TipConfiguration().capabilities(execution, layout['labware'], catalogue, addresses)
    assert result[0].supports(5) and not result[0].supports(150)
    assert result[-1].supports(150) and result[-1].supports(5)
    assert result[-1].minimum_uL == 10  # advisory value is retained
    assert execution == original
    del execution['tip_methods']['ST_L.rck']
    with pytest.raises(ValueError, match='Declare the installed method'):
        TipConfiguration().capabilities(execution, layout['labware'], catalogue, addresses)


def test_mix_cannot_be_split_to_fit_smaller_tip():
    program, layout, execution, bindings = mixed_inputs()
    execution['tips']['available_positions'] = ['small_stock/1']
    transfer = program['transfers'][0]
    transfer['self_transfer_policy'] = 'pipette_mix'
    transfer['aliquots'][0].update(source=deepcopy(transfer['target']), volume_uL=150)
    with pytest.raises(DriverPlanningError, match='one 150'):
        build_program_bundle_preparer().compile(program, layout, execution, bindings)


def mixed_device(tmp_path, *, sourced_ranges=False, only_large=False, disposal=None):
    import json
    from types import SimpleNamespace
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from culsma_driver_hamilton.simulation.interactors import HamiltonLocalSimulationInteractor
    from culsma_driver_hamilton.simulation.repository import FileHamiltonSimulationRepository
    from culsma_driver_hamilton.operations import ResolvedContainerRef
    program, layout, execution, _ = mixed_inputs()
    if disposal:
        execution['pipetting']['tip_disposal'] = disposal
    if sourced_ranges:
        use_volume_profiles(execution)
    if only_large:
        del execution['tip_methods']['TIP_50ulF_L.rck']
        execution['tips']['labware'] = 'large_stock'
        execution['tips']['available_positions'] = [f'large_stock/{i}' for i in range(1,10)]
    config = dict(schema='culsma_hamilton_device_v1', device_id='arbitrary_station', mode='simulation',
                  layout=layout, execution=execution, bindings={}, well_positions={})
    raw = {'schema': 'culsma_hamilton_local_loadout_v1',
        'profile': {'profile_id':'test', 'channel_index':1, 'min_volume_uL':'1', 'max_volume_uL':'300',
                    'volume_resolution_uL':'0.1', 'tip_capacity_uL':'300',
                    'liquid_classes':[m['liquid_class'] for m in execution['tip_methods'].values()],
                    'aspiration_heights_mm':['2.5'], 'dispense_heights_mm':['5']},
        'state': {'vessels':{'source':{'capacity_uL':'60000','volume_uL':'1000'},
                             'target':{'capacity_uL':'2000','volume_uL':'200'}},
                  'aliases':{'source/1':'source','target/1':'target'},
                  'available_tips':execution['tips']['available_positions'], 'waste_positions':['culsma_waste/1']}}
    path = tmp_path / 'loadout.json'
    from culsma_driver_hamilton.interactors.simulation_loading_interactor import HamiltonSimulationLoadingInteractor
    HamiltonSimulationLoadingInteractor().configure_tip_methods(raw,config)
    path.write_text(json.dumps(raw))
    backend = HamiltonLocalSimulationInteractor(FileHamiltonSimulationRepository(tmp_path / 'model'), path)
    device = HamiltonDeviceExecutionInteractor(build_program_bundle_preparer(), config, backend)
    bindings = tuple(SimpleNamespace(reference=ResolvedContainerRef(f'resolved_{name}'),
        allocation_step_id=f'alloc_resolved_{name}', labware=name, well='1', capacity_uL=2000,
        carrier_position=None) for name in ('source','target'))
    return device, backend, bindings


def transfer_intent(step, amount, *, mix=False):
    from dataclasses import dataclass
    from culsma_driver_hamilton.operations import TransferIntent, TransferAliquot, ResolvedContainerRef
    @dataclass(frozen=True)
    class OperationIntent(TransferIntent):
        selection_kind: str | None = None
    target = ResolvedContainerRef('resolved_target')
    return OperationIntent(step, target, (TransferAliquot(target if mix else ResolvedContainerRef('resolved_source'), amount),),
                           selection_kind='pipette_mix' if mix else None)


@pytest.mark.parametrize('extra', [{}, {'large_stock': 1}])
def test_projection_tracks_rack_and_reuse_without_mutating_the_session(tmp_path, extra):
    device, _, bindings = mixed_device(tmp_path)
    assert device.transfer_assessor.shared_method
    original = device.remaining_tip_positions()
    stock = {'small_stock': {'current_load_consumed': 8, 'blocked': [str(i) for i in range(1, 9)]}}
    before = deepcopy(stock)
    preview = device.transfer_assessor.consumable_projection(stock)
    def demand(step, amount, mix=False):
        return preview.project_transfer(transfer_intent(step, amount, mix=mix), bindings, ())[1]
    assert demand('first', 5) == {'small_stock': 1}
    assert demand('change', 150, True) == {'large_stock': 1}
    if extra:
        preview.break_sequence()
    assert demand('repeat', 150, True) == extra
    preview.break_sequence()
    assert demand('restart', 150, True) == {'large_stock': 1}
    with pytest.raises(DriverPlanningError):
        demand('exhausted', 5)
    assert device.remaining_tip_positions() == original and stock == before


@pytest.mark.parametrize('sourced_ranges', [False, True])
def test_stepwise_execution_restoration_and_rack_scoped_stock(tmp_path, sourced_ranges):
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    device, backend, bindings = mixed_device(tmp_path, sourced_ranges=sourced_ranges)
    for step, amount, rack in [('small',5,'small_stock'), ('large',150,'large_stock'), ('again',5,'small_stock')]:
        prepared = device.prepare(transfer_intent(step,amount), bindings)
        assert device.describe(prepared)['resource_requirements'] == {rack:1}
        outcome = device.execute(prepared, step)
        assert outcome['outcome'] == 'completed', outcome
        assert outcome['consumed_resources'] == {rack:1}
    assert device.tip_consumption == {'small_stock':2, 'large_stock':1}
    assert 'small_stock/1' not in device.remaining_tip_positions()
    assert 'large_stock/2' in device.remaining_tip_positions()
    restored = HamiltonDeviceExecutionInteractor(build_program_bundle_preparer(), device.configuration, backend)
    restored.restore_supply_loads({})
    restored.restore_consumables(device.tip_consumption)
    assert restored.remaining_tip_positions() == device.remaining_tip_positions()
    assert restored.next_tip_index == 3
    prepared = restored.prepare(transfer_intent('post_restore',150), bindings)
    assert prepared.report['tip_selections'][0]['position'] == '2'
    catalogue = restored.describe_workspace()
    assert {s['id']:s['available'] for s in catalogue['supplies']} == {'small_stock':7, 'large_stock':8}


def test_batch_uses_same_choices_and_local_native_actions(tmp_path):
    from types import SimpleNamespace
    device, backend, bindings = mixed_device(tmp_path)
    intents = [transfer_intent('bead',5), *[transfer_intent(f'mix{i}',150,mix=True) for i in range(5)],
               transfer_intent('last',5)]
    operations = tuple(SimpleNamespace(intent=i, bindings=bindings, description={}) for i in intents)
    prepared = device.prepare_batch('batch', operations)
    assert device.describe_batch(prepared)['resource_requirements'] == {'small_stock':2,'large_stock':1}
    outcome = device.execute(prepared, 'trial')
    assert outcome['outcome'] == 'completed', outcome
    events = outcome['payload']['backend']['action_results']
    assert [float(e['volume_uL']) for e in events if e['kind']=='aspirate'] == [5,0,5]
    mix, = [e for e in events if 'mix_cycles' in e]
    assert mix['mix_cycles'] == 5 and float(mix['mix_volume_uL']) == 150
    assert [e['location'] for e in events if e['kind']=='tip_pickup'] == ['small_stock/1','large_stock/1','small_stock/2']
    assert outcome['consumed_resources'] == {'small_stock':2,'large_stock':1}
    with pytest.raises(ValueError, match='Prepared sequence'):
        device.describe_batch(prepared)


def test_inventory_partial_receipts_do_not_guess_model_from_count():
    from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
    inventory = HamiltonTipInventoryInteractor()
    rows = [dict(step_id='s', action_id='s:stroke:0', rack='a',position='2',pickup=True),
            dict(step_id='t', action_id='t:stroke:0', rack='b',position='4',pickup=True)]
    assert inventory.confirmed_pickups(rows,'unknown',{'consumed_tips':1}) == []
    evidence = {'physical_receipt':{'pipetting':{'actions':[
        dict(step_id='t',stroke_id='t:stroke:0',action='tip_pickup',main_error=0)]}}}
    assert inventory.confirmed_pickups(rows,'unknown',evidence) == rows[1:]
    assert inventory.confirmed_pickups(rows,'completed',{}) == rows
    execution = {'tips':{'labware':'a','available_positions':['2','b/4','3','b/5']},'tip_methods':{}}
    assert inventory.resources(execution) == {'a':['2','3'],'b':['4','5']}
    assert inventory.remaining(execution,execution['tips']['available_positions'],{'a':1}) == ['b/4','a/3','b/5']
    with pytest.raises(ValueError,match='per-rack'):
        inventory.remaining(execution,execution['tips']['available_positions'],{'b':3})


@pytest.mark.parametrize('sourced_ranges', [False, True])
def test_preview_matches_compiler_and_missing_model_is_not_substituted(tmp_path, sourced_ranges):
    from culsma_driver_hamilton.instruments.pipetting.interactors import prepare_transfer
    from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
    device, _, bindings = mixed_device(tmp_path, sourced_ranges=sourced_ranges)
    placements = HamiltonDeviceLayoutInteractor.project(device.configuration['layout'])
    for amount in (5,150):
        intent = transfer_intent('preview',amount)
        preview = prepare_transfer(intent,device.configuration['execution'],placements,bindings)
        prepared = device.prepare(intent, bindings)
        stroke, = preview.payload.strokes
        tip = preview.payload.planning_context.tip_capabilities[stroke.tip_index]
        row, = prepared.report['tip_selections']
        assert (stroke.volume_uL,tip.model,tip.resource_id) == (row['volume_uL'],row['model'],row['rack'])
    execution = deepcopy(device.configuration['execution'])
    execution['tips']['available_positions'] = ['large_stock/1']
    with pytest.raises(DriverPlanningError,match='TIP_50ulF_L.rck has no available stock'):
        prepare_transfer(transfer_intent('missing',5),execution,placements,bindings)


@pytest.mark.parametrize('sourced_ranges', [False, True])
def test_os_profile_preview_and_configuration_resources_match_actual_selection(tmp_path, sourced_ranges):
    pytest.importorskip('culsma_os')
    from culsma_driver_hamilton.integrations.culsma_os.interactors.profile_execution import HamiltonProfileMethodContext
    from culsma_driver_hamilton.integrations.culsma_os.interactors.configuration_snapshot import HamiltonConfigurationSnapshotInteractor
    device, _, bindings = mixed_device(tmp_path, sourced_ranges=sourced_ranges)
    device.station_configuration = device.configuration
    context = HamiltonProfileMethodContext.profile_operation_context(device,'run',transfer_intent('mix',150,mix=True),bindings)
    assert context.tip_models == ('ST_L.rck',)
    assert context.aspiration_volumes_uL == (150.0,)
    snapshot = HamiltonConfigurationSnapshotInteractor().describe(device.configuration,device.layout_profile)
    assert snapshot.consumable_capacities == {'small_stock':9,'large_stock':9}
    assert snapshot.consumable_positions == {rack: [str(i) for i in range(1, 97)]
                                            for rack in ('small_stock', 'large_stock')}
    empty_secondary = deepcopy(device.configuration)
    empty_secondary['execution']['tips']['available_positions'] = ['small_stock/1']
    empty_snapshot = HamiltonConfigurationSnapshotInteractor().describe(empty_secondary, device.layout_profile)
    assert empty_snapshot.consumable_capacities == {'small_stock': 1, 'large_stock': 0}
    assert empty_snapshot.consumable_positions == snapshot.consumable_positions


@pytest.mark.parametrize('shared_class', [False, True])
def test_multichannel_and_head96_follow_selected_model_instead_of_primary_rack(shared_class):
    from processing_fixture import multichannel_inputs
    from culsma_driver_hamilton.instruments.pipetting.compilation_artifacts import validate_compilation_result
    program, layout, execution, bindings = multichannel_inputs(count=16,volumes=[150]*16)
    _, _, configured, _ = mixed_inputs()
    if shared_class:
        for method in configured['tip_methods'].values():
            method['liquid_class'] = 'Water'
    execution.update(tip_methods=configured['tip_methods'])
    layout['labware']['tips']['model'] = 'TIP_50ulF_L.rck'
    layout['labware']['large'] = dict(model='ST_L.rck',carrier='tip_carrier',site='2')
    execution['tips']['available_positions'] += [f'large/{i}' for i in range(1,17)]
    liquid = configured['tip_methods']['ST_L.rck']['liquid_class']
    execution['channel']['head96'] = {'tip_models': {'ST_L.rck': {
        'liquid_classes':{liquid:'Water_96'},'volume_range_uL':[10,300],
        'prepared_tip_supports':{'large':[str(i) for i in range(1,17)]}}}}
    execution['channel']['head96']['tip_models']['TIP_50ulF_L.rck'] = {
        'liquid_classes':{configured['tip_methods']['TIP_50ulF_L.rck']['liquid_class']:'Small_96'},
        'volume_range_uL':[1,50], 'prepared_tip_supports':{'tips':[str(i) for i in range(1,17)]}}
    program['channel_batches']['independent_steps'] = [[t['step_id'] for t in program['transfers']]]
    result,_,_ = build_program_bundle_preparer().compile(program,layout,execution,bindings)
    validate_compilation_result(result)
    assert {m.function_name for m in result.source_mapping if m.native_action=='aspirate'} == {'Head96Aspirate'}
    assert {result.profile.tip_positions[s.tip_index].labware_id for p in result.plans for s in p.payload.strokes} == {'large'}
    source = next(a.content.decode() for a in result.artifacts if a.name == result.entrypoint)
    assert '"Water_96"' in source and '"Small_96"' not in source


def test_declared_model_range_and_channel_limit_are_checked_separately():
    from culsma_driver_hamilton.layout_models import HamiltonLayoutCatalogue
    _,_,execution,_ = mixed_inputs()
    catalogue = {m.model_id:m for m in HamiltonLayoutCatalogue.models}
    methods = TipConfiguration().methods(execution, catalogue)
    assert [m.maximum_uL for m in methods] == [50,300]
    execution['channel']['max_volume_uL'] = 100
    assert TipConfiguration().methods(execution, catalogue)[1].maximum_uL == 100
    execution['tip_methods']['ST_L.rck']['min_volume_uL'] = 200
    large = TipConfiguration().methods(execution, catalogue)[1]
    assert (large.minimum_uL,large.maximum_uL) == (200,100)
    assert large.supports(50) and not large.supports(101)


def test_clearance_combines_all_selected_tips_without_lowering_the_route():
    from culsma_driver_hamilton.instruments.magnet.method import HamiltonPassiveMagnetMethodInteractor
    first = dict(rack_path='vessel.rck',endpoint='plate',pipette_traverse=dict(begin_min_tip_z_mm=250,end_min_tip_z_mm=260))
    second = dict(rack_path='vessel.rck',endpoint='plate',pipette_traverse=dict(begin_min_tip_z_mm=270,end_min_tip_z_mm=250))
    owner = object.__new__(HamiltonPassiveMagnetMethodInteractor)
    combined = owner.combine_clearances([first,second])
    assert combined['pipette_traverse'] == dict(begin_min_tip_z_mm=270,end_min_tip_z_mm=260)
    assert first['pipette_traverse']['begin_min_tip_z_mm'] == 250
    with pytest.raises(ValueError,match='incompatible'):
        owner.combine_clearances([first,{**second,'rack_path':'different.rck'}])


@pytest.mark.parametrize('change', ['report', 'distribution', 'load'])
def test_prepared_selection_rejects_changed_report_or_same_count_different_stock(tmp_path, change):
    device, _, bindings = mixed_device(tmp_path)
    if change == 'distribution':
        device.restore_consumables({'small_stock':1})
    prepared = device.prepare(transfer_intent('selected',150),bindings)
    if change == 'report':
        prepared.report['tip_selections'][0]['rack'] = 'small_stock'
    elif change == 'distribution':
        device.restore_consumables({'large_stock':1})
    else:
        device.tip_load_ids['large_stock'] = 'new_box'
    with pytest.raises(ValueError,match='Prepared tip selection or stock changed'):
        device.describe(prepared)


def test_failed_planning_keeps_inventory_and_old_context_unchanged(tmp_path):
    from culsma_driver_hamilton.instruments.pipetting.planning import advance_context
    from culsma_driver_hamilton.instruments.pipetting.interactors import prepare_transfer
    from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
    device, _, bindings = mixed_device(tmp_path)
    execution = device.configuration['execution']
    placements = HamiltonDeviceLayoutInteractor.project(device.configuration['layout'])
    plan = prepare_transfer(transfer_intent('small',5),execution,placements,bindings)
    before = plan.payload.planning_context
    assert TipLifecycle().resource_effects(before,plan.payload.strokes) == plan.resource_effects
    after = advance_context(before,plan)
    assert before.next_tip_index == 0 and before.consumed_tip_indices == ()
    assert after.next_tip_index == 1 and after.consumed_tip_indices == (0,)
    with pytest.raises(ValueError,match='snapshot'):
        advance_context(after,plan)
    remaining = device.remaining_tip_positions()
    with pytest.raises(DriverPlanningError):
        device.prepare(transfer_intent('oversized_mix',400,mix=True),bindings)
    assert device.remaining_tip_positions() == remaining


def test_multiple_aliquots_choose_independently_and_large_transfer_keeps_legacy_splitting():
    program,layout,execution,bindings = mixed_inputs()
    transfer = program['transfers'][0]
    transfer['aliquots'] = [{**transfer['aliquots'][0], 'volume_uL':amount} for amount in (5,150,600)]
    owner = build_program_bundle_preparer()
    result,_,_ = owner.compile(program,layout,execution,bindings)
    strokes = result.plans[0].payload.strokes
    assert [s.volume_uL for s in strokes] == [5,150,300,300]
    assert [s.aliquot_index for s in strokes] == [0,1,2,2]
    report = owner.tip_selection_report(result)
    assert report['tip_resource_requirements'] == {'small_stock':1,'large_stock':3}
    assert report['resource_step_ids'] == {
        'small_stock': [transfer['step_id']], 'large_stock': [transfer['step_id']] * 3}


def test_legacy_single_model_mix_preserves_volume_or_reports_missing_capacity():
    program,layout,execution,bindings = ProgramBundleFixture.inputs()
    layout['labware']['tips']['model'] = 'TIP_50ulF_L.rck'
    transfer = program['transfers'][0]
    transfer['self_transfer_policy'] = 'pipette_mix'
    transfer['aliquots'][0].update(source=deepcopy(transfer['target']),volume_uL=150)
    with pytest.raises(DriverPlanningError,match='retain its requested volume'):
        build_program_bundle_preparer().compile(program,layout,execution,bindings)


def test_independent_simulator_checks_actual_tip_capacity_and_method():
    from decimal import Decimal
    from types import SimpleNamespace
    from culsma_driver_hamilton.simulation.tips import load_tip_methods, validate_tip_aspiration
    raw = {'rack':dict(minimum_uL=1,maximum_uL=50,capacity_uL=50,liquid_classes=['SmallWater'])}
    profile = SimpleNamespace(tip_methods=load_tip_methods(raw))
    validate_tip_aspiration(profile,'rack/1',Decimal(5),Decimal(0),'SmallWater')
    for volume, held, liquid in [(150,0,'SmallWater'),(30,30,'SmallWater'),(5,0,'LargeWater')]:
        with pytest.raises(ValueError,match='HAM_LOCAL_TIP_METHOD_MISMATCH'):
            validate_tip_aspiration(profile,'rack/1',Decimal(volume),Decimal(held),liquid)
    with pytest.raises(ValueError,match='HAM_LOCAL_TIP_METHOD_INVALID'):
        load_tip_methods({'rack':{**raw['rack'],'maximum_uL':100}})


def test_simulation_loading_publishes_all_rack_methods(tmp_path):
    import json
    device,_,_ = mixed_device(tmp_path)
    raw = json.loads((tmp_path/'loadout.json').read_text())
    profile = raw['profile']
    assert profile['min_volume_uL'] == '1'
    assert profile['tip_methods']['small_stock']['capacity_uL'] == 50
    assert profile['tip_methods']['large_stock']['minimum_uL'] == 10
    assert 'StandardVolume_Water_DispenseJet_Empty' in profile['tip_methods']['large_stock']['liquid_classes']
    from culsma_driver_hamilton.interactors.simulation_loading_interactor import HamiltonSimulationLoadingInteractor
    from culsma_driver_hamilton.simulation.interactors import HamiltonTransferSimulationInteractor
    device.configuration['well_positions'] = {'target': {'A1':'1'}}
    catalogue = device.describe_workspace()
    loads = [dict(labware=name, model=device.configuration['layout']['labware'][name]['model'],
                  containers=[dict(well=well, volume_uL=volume)])
             for name,well,volume in [('source','1',1000),('target','A1',200)]]
    loaded = HamiltonSimulationLoadingInteractor().build_loadout(raw, device.configuration, catalogue,
                                                                 loads, catalogue['supplies'])
    compatibility, state = HamiltonTransferSimulationInteractor().loadout(loaded)
    assert set(compatibility.tip_methods) == {'small_stock','large_stock'}
    assert len(state.available_tips) == 18


@pytest.mark.parametrize("requirement, status", [("aseptic", "partial"), ("spread", "unmet")])
def test_incomplete_methods_are_not_execution_capabilities(tmp_path, requirement, status):
    pytest.importorskip("culsma_os")
    from culsma_driver_hamilton.integrations.culsma_os.interactors.configuration_snapshot import HamiltonConfigurationSnapshotInteractor
    from culsma_driver_hamilton.instruments.pipetting.planning import HamiltonTransferTranslator
    from culsma_os.device_manager.instruments.pipetting.interactors import PipettingCapabilityInteractor

    device, _, _ = mixed_device(tmp_path)
    snapshot = HamiltonConfigurationSnapshotInteractor().describe(device.configuration, device.layout_profile)
    request = replace(transfer_intent('test', 50), requirements=(requirement,))
    translator = HamiltonTransferTranslator()
    assert translator.resolve_constraints(request)[0].status == status
    with pytest.raises(ValueError, match="TRANSFER_CONSTRAINT_UNSUPPORTED"):
        PipettingCapabilityInteractor().require_supported(request.requirements, snapshot)
    with pytest.raises(DriverPlanningError) as error:
        translator.prepare(request, None)
    assert error.value.code == "DRV_HAM_SEMANTICS_UNSUPPORTED"
    assert translator.resolve_constraints(replace(request, requirements=())) == ()


def test_pickup_receipt_distinguishes_numeric_success_from_boolean_and_invalid_reports():
    from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
    inventory = HamiltonTipInventoryInteractor()
    selections = [dict(step_id='s', action_id='a', rack='rack', position='1', pickup=True)]
    row = dict(step_id='s', stroke_id='a', action='tip_pickup', main_error=0)
    for code in (False, 0.0, '0', None):
        report = {'pipetting': {'actions': [{**row, 'main_error': code}]}}
        assert inventory.confirmed_pickups(selections, 'unknown', report) == []
    invalid = {'pipetting': {'status': 'invalid', 'actions': [row]}}
    assert inventory.confirmed_pickups(selections, 'unknown', invalid) == []
    assert inventory.confirmed_pickups(selections, 'unknown', {'pipetting': {'actions': [row]}}) == selections
