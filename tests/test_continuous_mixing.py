"""Preserve protocol cycles through native lowering, decoding and error evidence."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
import json
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from culsma_driver_hamilton.instruments.pipetting.mixing import HamiltonContinuousMixing, MixingHeightSelection
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.instruments.pipetting.channel_batch_emission import HamiltonChannelBatchEmission
from culsma_driver_hamilton.instruments.pipetting.catalog import method_libraries
from culsma_driver_hamilton.instruments.pipetting.actions import HamiltonActionSerializationInteractor
from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor, HamiltonTransferSimulationInteractor
from culsma_driver_hamilton.simulation.models import SimulationCompatibilityProfile, SimulationState, SimulationError
from culsma_driver_hamilton.simulation.mixing import HamiltonMixSimulation
from culsma_driver_hamilton.venus.simulation.pipetting import PipettingEvidenceInteractor
from culsma_driver_hamilton.venus.simulation.progress import VenusRunProgress
from test_tip_selection import mixed_inputs, mixed_device, transfer_intent
from aspiration.test_detected_source import geometry, limits


def inputs(count=5, volume=150):
    program, layout, execution, bindings = mixed_inputs()
    template = program['transfers'][0]
    program['transfers'] = []
    for i in range(count):
        mix = deepcopy(template)
        mix.update(step_id=f'mix{i}', self_transfer_policy='pipette_mix')
        mix['aliquots'][0].update(source=deepcopy(mix['target']), volume_uL=volume)
        program['transfers'].append(mix)
    return program, layout, execution, bindings


def compile_mix(count=5, volume=150, mutate=None):
    args = inputs(count, volume)
    if mutate:
        mutate(*args)
    original = deepcopy(args)
    result, _, _ = build_program_bundle_preparer().compile(*args)
    assert args == original
    return result


def model(result, inventory='205'):
    classes = tuple(dict.fromkeys(s.liquid_class for p in result.plans for s in p.payload.strokes))
    profile = SimulationCompatibilityProfile('mix-test', 1, '1', '1000', '0.1', '1000', classes, ('2.5',), ('5',))
    decoded = HamiltonMethodDecodeInteractor().decode(result.artifacts, result.entrypoint, profile)
    tips = [a.location for a in decoded.actions if a.kind == 'tip_pickup']
    waste = [a.location for a in decoded.actions if a.kind == 'tip_eject']
    state = SimulationState(vessels={'v': dict(capacity_uL='2000', volume_uL=inventory)},
                            aliases={'target/1': 'v'}, available_tips=tips, waste_positions=waste)
    return profile, decoded, state


def test_five_cycles_are_one_native_mix_without_extra_draw_or_per_cycle_travel():
    result = compile_mix()
    actions = [a for f in result.fragments for a in f.actions]
    assert [a.native_action for a in actions] == ['tip_pickup', 'aspirate', 'tip_eject']
    mix = actions[1]
    params = {a.name:a.value for a in mix.arguments}
    assert (params['mixCycles'], params['mixVolume'], params['mixPosition']) == (5,150,0)
    assert params['liquidFollowing'] == params['capacitiveLLD'] == 0
    assert [s for s,*_ in mix.source_members] == [f'mix{i}' for i in range(5)]
    assert len(result.plans) == 5
    assert len({s.tip_index for p in result.plans for s in p.payload.strokes}) == 1
    assert result.plans[0].payload.planning_context.tip_capabilities[mix.stroke.tip_index].capacity_uL == 300
    mappings = [m for m in result.source_mapping if m.purpose == 'mix_cycle']
    assert [m.step_id for m in mappings] == [f'mix{i}' for i in range(5)]
    assert len({m.hsl_line for m in mappings}) == 1
    profile, decoded, state = model(result)
    assert [a.volume_uL for a in decoded.actions if a.kind == 'aspirate'] == ['0']
    events = [HamiltonTransferSimulationInteractor().apply(a,state,profile) for a in decoded.actions]
    assert state.vessels['v']['volume_uL'] == '205'
    assert not state.tip_attached and D(state.channel_volume_uL) == 0
    assert len(state.used_tips) == 1
    event, = [e for e in events if 'mix_cycles' in e]
    assert event['mix_cycles'] == 5 and D(event['mix_volume_uL']) == 150
    report = json.loads(next(a.content for a in result.artifacts if a.name == 'continuous-mixing.json'))
    assert report['ordinary_cycle_step_ids'] == []


@pytest.mark.parametrize('count,volume,expected', [(1,5,[1]), (7,40,[7]), (100,150,[99,1])])
def test_cycles_and_volume_come_from_program_not_example_constants(count,volume,expected):
    result = compile_mix(count, volume)
    actions = [a for f in result.fragments for a in f.actions if a.source_members]
    assert [len(a.source_members) for a in actions] == expected
    assert all({p.name:p.value for p in a.arguments}['mixVolume'] == volume for a in actions)
    assert sum(len(a.source_members) for a in actions) == count


@pytest.mark.parametrize('channel_batches', [False, True])
def test_nontransfer_barrier_and_changed_volume_are_not_fused(channel_batches):
    def change(program, *_):
        program['operation_order'] = ['mix0', 'mix1', 'hold', 'mix2', 'mix3', 'mix4']
        program['transfers'][4]['aliquots'][0]['volume_uL'] = 100
        if channel_batches:
            program['channel_batches'] = {'schema': 'culsma_channel_batches_v1',
                'batches': [[dict(step_id=t['step_id'], channel=1)] for t in program['transfers']]}
    result = compile_mix(mutate=change)
    assert [len(a.source_members) for f in result.fragments for a in f.actions if a.source_members] == [2,2,1]
    # The existing planner, rather than a new emitter argument, preserves the barrier.
    left, right = (result.plans[i].payload.strokes[0] for i in (1, 2))
    assert left.eject and right.pickup and left.tip_index != right.tip_index


def test_mounted_clearance_surrounds_group_and_is_not_lowered_between_cycles():
    # Profile binding uses the existing profile API, without assuming a config alias.
    result = compile_mix()
    from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse
    from culsma_driver_hamilton.instruments.pipetting.multichannel_emission import HamiltonMultichannelEmission
    from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
    fragments = tuple(replace(f,pipette_traverse=PipetteTraverse(290,300)) for f in result.fragments)
    phases = HamiltonMultichannel().build_phase_batches(fragments,result.profile)
    _,_,entries=method_libraries(result.artifacts)
    _,body,_=HamiltonMultichannelEmission().render_phases(phases,result.profile,entries,HamiltonActionSerializationInteractor())
    source='\n'.join(body)
    assert source.count('MountedTraverse(') == 2  # mix and ejection, not every cycle
    assert source.count('MountedRetract(') == 2  # pickup and completed mix
    assert ', 300);' in source and source.count('Channel_Aspirate_002(') == 1


def test_mix_height_uses_terminal_inventory_and_unknown_source_probes_once():
    g,p=geometry(),limits()
    selector=MixingHeightSelection()
    known=selector.select(g,p,D(205),D(150),'test')
    assert known.mode == 'fixed'
    assert g.volume_at(known.height_mm) < D(55)
    live=selector.select(g,p,None,D(150),'test')
    assert live and all(b.decision.mode=='fixed' for b in live.bands)
    assert live.select_height(D('7')).mode=='fixed'
    assert live.select_height(D('.1')) is None
    assert selector.select(g,p,D(150),D(150),'test') is None  # not aspirate-all
    assert selector.select(g,dict(p,capacitive={}),None,D(150),'test') is None


@pytest.mark.parametrize('available', ['149','0'])
def test_zero_main_volume_does_not_bypass_mix_inventory_check(available):
    profile,decoded,state=model(compile_mix(),available)
    with pytest.raises(SimulationError,match='INVENTORY_INSUFFICIENT'):
        for action in decoded.actions:
            HamiltonTransferSimulationInteractor().apply(action,state,profile)
    assert state.vessels['v']['volume_uL']==available


@pytest.mark.parametrize('parameter,value', [('mixPosition',2),('mixCycles',2.5),('mixVolume',301),('liquidFollowing',1)])
def test_native_mix_parameters_are_checked_independently(parameter,value):
    result=compile_mix()
    profile,_,_=model(result)
    profile=replace(profile,max_volume_uL='300')
    action=next(a for f in result.fragments for a in f.actions if a.source_members)
    params={a.name:a.value for a in action.arguments}
    params[parameter]=value
    with pytest.raises(SimulationError,match='MIX_INVALID'):
        HamiltonMixSimulation().validate(params,D(0),profile)
    params[parameter]={a.name:a.value for a in action.arguments}[parameter]
    with pytest.raises(SimulationError,match='MIX_INVALID'):
        HamiltonMixSimulation().validate(params,D(20),profile)


def test_group_failure_does_not_report_any_cycle_returned(tmp_path):
    device,_,bindings=mixed_device(tmp_path)
    operations=tuple(SimpleNamespace(intent=transfer_intent(f'mix{i}',150,mix=True),bindings=bindings,description={}) for i in range(5))
    prepared=device.prepare_batch('mix-batch',operations)
    source=next(a.content.decode() for a in prepared.artifacts if a.name=='execution_batch_generated.hsl')
    assert source.count('Channel_Aspirate_002(')==1
    assert source.index('CheckChannel(ML_STAR,stepResults',source.index('Channel_Aspirate_002(')) < source.index('STEP_RETURNED mix1')
    traces=[f'USER : Trace - complete; [CULSMA_BATCH] STEP_BEGIN mix{i}' for i in range(5)]
    observed=VenusRunProgress.observe(traces+['LIBRARY : 1000ul Channel Aspirate - error;'])
    assert observed['completed_count']==0 and len(observed['current_steps'])==5
    contract=json.loads(next(a.content for a in prepared.artifacts if a.name=='pipetting-monitoring.json'))
    assert contract['enabled']
    mix=next(a for a in contract['actions'] if a.get('purpose')=='continuous_mix')
    assert mix['mix_cycles']==5 and not mix['per_cycle_completion_observed']
    lines=[]
    for action in contract['actions']:
        token=action['token'];error=70 if token==mix['token'] else 0
        lines += [f'USER : Trace - complete; [CULSMA_PIPETTING] BEGIN {token}',
                  f'USER : Trace - complete; [CULSMA_PIPETTING] RESULT {token} error={error}']
        if error:break
    evidence=PipettingEvidenceInteractor().evaluate(contract,lines,'physical')
    assert evidence['status']=='failed' and not evidence['volume_measured']
    assert evidence['faults'][0]['member_step_ids']==[f'mix{i}' for i in range(5)]


def test_local_decoder_rejects_removed_native_failure_guard():
    result=compile_mix()
    profile,_,_=model(result)
    artifact=next(a for a in result.artifacts if a.name==result.entrypoint)
    lines=[line for line in artifact.content.decode().splitlines() if not line.startswith('// $$author=')]
    lines=[line for line in lines if not line.startswith('if(monitoringError<0)')]
    changed=make_hsl_artifact(artifact.name,lines)
    artifacts=tuple(changed if a.name==artifact.name else a for a in result.artifacts)
    with pytest.raises(SimulationError,match='MONITORING_INVALID'):
        HamiltonMethodDecodeInteractor().decode(artifacts,result.entrypoint,profile)


@pytest.mark.parametrize('known', [True,False])
@pytest.mark.parametrize('tip_model', ['ST_L.rck', 'STF_L.rck'])
def test_actual_plate_and_300ul_tip_geometry_with_205ul_and_five_150ul_cycles(known, tip_model):
    from culsma_driver_hamilton.assembly import build_configuration_profile
    from culsma_driver_hamilton.instruments.pipetting.aspiration.profiles import AspirationProfiles
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection
    program,layout,execution,bindings=inputs()
    if tip_model == 'STF_L.rck':
        layout['labware']['large_stock']['model'] = tip_model
        method = execution['tip_methods'].pop('ST_L.rck')
        method['liquid_class'] = 'StandardVolumeFilter_Water_DispenseJet_Empty'
        execution['tip_methods'][tip_model] = method
    layout['carriers']['plates'].update(model='CAR_HHS_3DWP',track='20')
    layout['labware']['target']['model']='ABg_96_VB_DWP_2200ul'
    bindings[1]['position']='A1'
    execution['channel']['id']='independent-channel-1'
    execution['capacities_uL']['target']=2200
    execution['pipetting']['monitoring']=dict(liquid_level='capacitive',aspiration='disabled',submerge_depth_mm=2)
    profiles=AspirationProfiles(dict(layout=layout,execution=execution),build_configuration_profile())
    snapshots={f'mix{i}':{'resolved_target':205 if known else None} for i in range(5)}
    selection=StrokeSelection(profiles,snapshots)
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings,aspiration=selection)
    mix,=[a for f in result.fragments for a in f.actions if a.source_members]
    assert len(mix.source_members)==5
    assert mix.function_name==('Channel_Aspirate_002' if known else 'Channel_AdaptiveAspirate')
    decision=mix.stroke.aspiration
    assert decision.mode==('fixed' if known else 'detected')
    assert MixingHeightSelection().select_stroke(result.plans[0], result.profile, profiles,
        D(205) if known else None, 'home') == decision
    if not known:
        assert all(b.decision.mode=='fixed' for b in decision.bands)
        from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
        encoded = decision.encode()
        assert len(encoded) > 20000  # Original VENUS lexer-overflow reproducer.
        decoder = HamiltonMethodDecodeInteractor()
        assert decoder.arguments(decoder.compact(hsl_string(encoded))) == [('string', encoded)]
    # Non-native paths keep the ordinary selector's decision, including live LLD.
    from culsma_driver_hamilton.instruments.pipetting.monitoring import AspirationMonitoring
    plan = result.plans[0]
    stroke = plan.payload.strokes[0]
    context = plan.payload.planning_context
    expected = profiles.select(stroke.source.labware_id, stroke.source.position,
        result.profile.tip_positions[stroke.tip_index].labware_id, context.channel_id,
        stroke.liquid_class or context.liquid_class, 'home', D(205) if known else None, D(150))
    ordinary_profiles = (
        replace(result.profile, channel_batches=(), monitoring=replace(result.profile.monitoring,
            aspiration=AspirationMonitoring.MAD_1000UL)),
        replace(result.profile, channel_batches=((dict(step_id=plan.step_id, channel=1),
            dict(step_id='other-well', channel=2)),)),
    )
    for ordinary_profile in ordinary_profiles:
        assert not HamiltonContinuousMixing().supports(plan, ordinary_profile)
        bound = StrokeSelection(profiles, snapshots).bind(plan,
            SimpleNamespace(step_id=plan.step_id, target=SimpleNamespace(container_id='resolved_target'),
                aliquots=(SimpleNamespace(source=SimpleNamespace(container_id='resolved_target')),)), ordinary_profile)
        assert bound.payload.strokes[0].aspiration == expected
    profile=SimulationCompatibilityProfile('actual-geometry',1,'1','1000','0.1','1000',
        tuple(dict.fromkeys(s.liquid_class for p in result.plans for s in p.payload.strokes)),('2.5',),('5',),
        aspiration_methods=tuple(profiles.simulation_rules(['target'],['large_stock'])))
    decoded=HamiltonMethodDecodeInteractor().decode(result.artifacts,result.entrypoint,profile)
    state=SimulationState(vessels={'v':dict(volume_uL='205',capacity_uL='2200')},aliases={'target/A1':'v'},
        available_tips=[a.location for a in decoded.actions if a.kind=='tip_pickup'],
        waste_positions=[a.location for a in decoded.actions if a.kind=='tip_eject'])
    for action in decoded.actions:
        HamiltonTransferSimulationInteractor().apply(action,state,profile)
    assert state.vessels['v']['volume_uL']=='205'


def test_mixing_owner_direct_group_and_fallback_contracts():
    from culsma_driver_hamilton.instruments.pipetting.actions import HamiltonTransferFragmentInteractor
    result=compile_mix()
    profile=replace(result.profile,channel_batches=())
    fragments=tuple(HamiltonTransferFragmentInteractor().execute(p,profile,i) for i,p in enumerate(result.plans))
    owner=HamiltonContinuousMixing()
    assert owner.eligible(fragments[0]) and owner.compatible(fragments[0],fragments[1])
    order=tuple(p.step_id for p in result.plans)
    assert owner.supports(result.plans[0],profile)
    assert owner.groups(fragments,profile)==(fragments,)
    lowered,effective=owner.lower(fragments,profile)
    assert effective.monitoring.native_results
    assert len(json.loads(owner.report(lowered).content)['groups'])==1
    assert owner.expand_source_mapping(result)==result  # idempotent expansion
    ordinary=replace(fragments[0],plan=replace(fragments[0].plan,
        payload=replace(fragments[0].plan.payload,tip_policy='fresh_per_stroke')))
    assert not owner.eligible(ordinary)
    assert not owner.supports(ordinary.plan,profile)
    assert owner.lower((ordinary,),profile)==((ordinary,),profile)


def test_mad_and_parallel_steps_keep_ordinary_cycles_with_visible_report():
    from culsma_driver_hamilton.instruments.pipetting.actions import HamiltonTransferFragmentInteractor
    from culsma_driver_hamilton.instruments.pipetting.monitoring import AspirationMonitoring
    result=compile_mix()
    profile=replace(result.profile,channel_batches=(),monitoring=replace(result.profile.monitoring,
        aspiration=AspirationMonitoring.MAD_1000UL))
    fragments=tuple(HamiltonTransferFragmentInteractor().execute(p,profile,i) for i,p in enumerate(result.plans))
    owner=HamiltonContinuousMixing()
    order=tuple(p.step_id for p in result.plans)
    assert owner.groups(fragments,profile)==()
    report=json.loads(owner.report(fragments).content)
    assert report['ordinary_cycle_step_ids']==list(order)
    profile=replace(profile,monitoring=result.profile.monitoring,
        channel_batches=(tuple(dict(step_id=s,channel=i+1) for i,s in enumerate(order)),))
    assert owner.groups(fragments,profile)==()


@pytest.mark.parametrize('name', ['Channel_Aspirate_002','Channel_AdaptiveAspirate'])
def test_native_sdk_record_binds_main_draw_and_mix_as_separate_fields(name):
    from collections import Counter
    from pathlib import Path
    from aspiration.test_pre_hardware_regressions import sdk_record_tokens
    root=Path(__file__).parents[1]/'src/culsma_driver_hamilton/instruments/pipetting/sdk'
    tokens=sdk_record_tokens((root/(name+'.stp')).read_bytes(),'8a73d258_6ca0_436b_a63351b9d91b913a')
    for field,binding in [('1-534183924','l_arrVolumes[*1]'),('1-534183914','l_arrMixCycles[*1]'),
                          ('1-534183915','l_arrMixVolume[*1]'),('1-534183913','l_arrMixPosition[*1]')]:
        assert Counter(tokens[i+1] for i,t in enumerate(tokens[:-1]) if t==field)=={binding:16}


@pytest.mark.parametrize('detected', [False, True])
def test_mixing_simulator_owns_height_verification_and_rejects_tampering(detected):
    from culsma_driver_hamilton.simulation.aspiration import AspirationSimulationRules, verify_aspiration
    from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry
    container = dict(positions=['A1'], volume_segments=[[10, 100, 0, 0]],
                     inner_radius_mm=[[0, 5], [10, 5]], native_floor_mm=0)
    tip = dict(outer_radius_mm=[[0, '.2'], [20, 1]], inlet_top_mm=0)
    rule = dict(labware='plate', rack='tips', liquid_class='Water', mounted=False,
                container=container, tip=tip, limits=limits(), evidence='test geometry')
    profile = SimpleNamespace(aspiration_methods=(rule,), aspiration_heights_mm=('2.5',))
    state = SimpleNamespace(plate_locations={}, tip_identity='tips/1', used_tips=['old-rack/1'])
    selection = MixingHeightSelection().select(Geometry.from_records(container, tip), rule['limits'],
                                              None if detected else D(205), D(150), rule['evidence'])
    params = {name: str(value) for name, (value, _, _) in selection.arguments().items()}
    params['liquidClass'] = 'Water'
    action = SimpleNamespace(location='plate/A1', parameters=tuple(params.items()))
    resolver = AspirationSimulationRules()
    assert resolver.resolve(action, state, profile) is rule
    owner = HamiltonMixSimulation()
    owner.verify_aspiration(action, state, profile, D(205), D(150))
    key = 'livePolicy' if detected else 'liquidHeight'
    bad = {**params, key: 'corrupted' if detected else '9'}
    with pytest.raises(SimulationError, match='ASPIRATION_METHOD_MISMATCH'):
        owner.verify_aspiration(SimpleNamespace(location=action.location, parameters=tuple(bad.items())),
                                state, profile, D(205), D(150))
    with pytest.raises(SimulationError, match='ASPIRATION_METHOD_MISMATCH'):
        owner.verify_aspiration(action, state, profile, D(100), D(150))
    empty = SimpleNamespace(aspiration_methods=())
    assert resolver.resolve(action, state, empty) is None
    assert owner.verify_aspiration(action, state, empty, D(205), D(150)) is None
    assert verify_aspiration(action, state, empty, D(205), D(150)) is None
    ambiguous = SimpleNamespace(aspiration_methods=(rule, rule))
    with pytest.raises(SimulationError, match='ASPIRATION_PROFILE_INVALID'):
        resolver.resolve(action, state, ambiguous)


@pytest.mark.parametrize('disposal,expected', [('discard', 1), ('return_to_origin', 0)])
def test_count_confirmed_waste_for_two_shared_tip_batches(tmp_path, disposal, expected):
    from culsma_driver_hamilton.instruments.pipetting.tips.models import TipAction
    device, backend, bindings = mixed_device(tmp_path, disposal=disposal)
    discarded = 0
    for batch in range(2):
        members = tuple(SimpleNamespace(intent=transfer_intent(f'mix{batch}_{i}', 150, mix=True),
                                        bindings=bindings, description={}) for i in range(5))
        plan = device.prepare_batch(f'batch{batch}', members)
        result = device.execute(plan, f'attempt{batch}')
        assert result['outcome'] == 'completed', result
        assert result['consumed_resources'] == {'large_stock': 1}
        events = result['payload']['backend']['action_results']
        eject, = [e for e in events if e['kind'] == TipAction.EJECT and e['status'] == 'returned']
        waste = backend.repository.load()['state']['waste_positions']
        discarded += int(eject['location'] in waste)
        assert discarded == (batch + 1) * expected


def test_return_to_origin_is_not_staging_or_fresh_stock(tmp_path):
    device, backend, bindings = mixed_device(tmp_path, disposal='return_to_origin')
    for index in ('1', '2'):
        plan = device.prepare(transfer_intent('use' + index, 5), bindings)
        result = device.execute(plan, 'use' + index)
        assert result['outcome'] == 'completed', result
        assert result['consumed_resources'] == {'small_stock': 1}
        payload = result['payload']
        assert payload['returned_tip_positions'] == payload['consumable_positions'] == {'small_stock': [index]}
        assert 'small_stock/' + index not in device.remaining_tip_positions()
        assert 'small_stock/' + index not in backend.repository.load()['state']['available_tips']


def test_continuous_mix_returns_only_once_after_final_cycle():
    result = compile_mix(mutate=lambda p, l, e, b: e['pipetting'].update(tip_disposal='return_to_origin'))
    profile, decoded, state = model(result)
    state.waste_positions = ['culsma_waste/1']
    events = [HamiltonTransferSimulationInteractor().apply(a, state, profile) for a in decoded.actions]
    assert [a['location'] for a in events if a.get('returned_to_origin')] == state.used_tips
    assert len(state.used_tips) == 1
    assert not state.available_tips and not state.tip_attached
    assert not state.returned_tip_origins


def test_batch_returns_only_confirmed_ejections_at_the_original_position(tmp_path):
    from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
    device, _, bindings = mixed_device(tmp_path, disposal='return_to_origin')
    operations = tuple(SimpleNamespace(intent=transfer_intent(f'mix{i}', 150, mix=True),
                                       bindings=bindings, description={}) for i in range(5))
    plan = device.prepare_batch('batch', operations)
    selections = plan.report['tip_selections']
    expected = {'large_stock': ['1']}
    inventory = HamiltonTipInventoryInteractor()
    contract = json.loads(next(a.content for a in plan.artifacts if a.name == 'pipetting-monitoring.json'))
    assert contract['enabled']
    eject, = [a for a in contract['actions'] if a['action'] == 'tip_eject']
    def confirmed(**changes):
        row = {**eject, 'main_error': 0, **changes}
        return inventory.confirmed_returns(selections, expected, {'physical_receipt': {'pipetting': {'actions': [row]}}})
    assert confirmed() == expected
    assert not confirmed(main_error=1)
    assert not confirmed(main_error=False)
    assert not inventory.confirmed_returns(selections, expected, {'pipetting': {
        'status': 'invalid', 'actions': [{**eject, 'main_error': 0}]}})
    assert not confirmed(position='2')
    assert not confirmed(step_id='mix0')
    assert not confirmed(stroke_id=eject['stroke_id'] + ':stage')
    result = device.execute(plan, 'one')
    assert result['outcome'] == 'completed', result
    assert result['payload']['returned_tip_positions'] == expected
    assert result['consumed_resources'] == {'large_stock': 1}


def test_tip_disposal_is_typed_for_configuration_and_direct_profile_updates():
    from enum import StrEnum
    from culsma_driver_hamilton.instruments.pipetting.tips.models import TipDisposal
    from culsma_driver_hamilton.models import MethodPreparationError

    class Other(StrEnum):
        DISCARD = 'discard'

    default = compile_mix().profile
    assert default.tip_disposal is TipDisposal.DISCARD
    changed = replace(default, tip_disposal='return_to_origin')
    assert changed.tip_disposal is TipDisposal.RETURN_TO_ORIGIN
    for value in (Other.DISCARD, 'unknown', None, []):
        with pytest.raises(MethodPreparationError) as error:
            replace(default, tip_disposal=value)
        assert error.value.code == 'HAM_TIP_POLICY_UNSUPPORTED'
    with pytest.raises(MethodPreparationError, match='Unknown tip disposal'):
        compile_mix(mutate=lambda p, l, e, b: e['pipetting'].update(tip_disposal='unknown'))
