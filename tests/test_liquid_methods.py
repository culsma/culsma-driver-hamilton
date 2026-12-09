"""Per-source method choice survives ordinary, grouped and native lowering."""
from copy import deepcopy
import pytest
from culsma_driver_hamilton.instruments.pipetting.liquid_methods import HamiltonLiquidMethods
from culsma_driver_hamilton.assembly import build_program_bundle_preparer
from processing_fixture import ProgramBundleFixture, multichannel_inputs


def test_source_type_and_tip_model_choose_method_without_changing_request():
    execution={'liquid_class':'Water','pipetting':{'dispense_mode':1}}
    owner=HamiltonLiquidMethods(execution, {'small':'ST_L.rck','large':'HTF_L'})
    assert owner.select(('whole_blood',),'small')[0]=='StandardVolume_Serum_DispenseJet_Empty'
    assert owner.select(('whole_blood','buffer'),'large')[0]=='HighVolume_Serum_DispenseJet_Empty'
    assert owner.select(('buffer',),'small')[0]=='Water'
    assert owner.select((),'small')[0]=='Water'
    assert owner.allows_capacitive('small','StandardVolume_Serum_DispenseJet_Empty')
    assert not owner.allows_capacitive('small','HighVolume_Serum_DispenseJet_Empty')


@pytest.mark.parametrize('model,liquid', [('HTF_L','HighVolume_Serum_DispenseJet_Empty'), ('ST_L.rck','StandardVolume_Serum_DispenseJet_Empty')])
def test_ordinary_native_aspirate_and_dispense_use_same_source_method(model, liquid):
    program,layout,execution,bindings=ProgramBundleFixture.inputs()
    layout['labware']['tips']['model'] = model
    program['transfers'][0]['aliquots'][0]['material_types']=['whole_blood']
    before=deepcopy(program)
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings)
    fragment=result.fragments[0]
    actions=[a for a in fragment.actions if a.native_action in ('aspirate','dispense')]
    assert len(actions)==2
    for action in actions:
        params={a.name:a.value for a in action.arguments}
        assert params['liquidClass']==liquid
        assert action.stroke.volume_uL==100
    assert program==before
    source=next(a.content.decode() for a in result.artifacts if a.name==result.entrypoint)
    assert source.count('"'+liquid+'"')==2


def test_mixed_liquids_split_channels_and_do_not_reuse_water_head96_class():
    program,layout,execution,bindings=multichannel_inputs(16)
    for t in program['transfers'][:8]:t['aliquots'][0]['material_types']=['whole_blood']
    execution['channel']['head96']={'tip_models':{'HTF_L':{'liquid_classes':{'Water':'Water96'},'volume_range_uL':[10,300],'prepared_tip_supports':{'tips':execution['tips']['available_positions']}}}}
    program['channel_batches']['independent_steps']=[[t['step_id'] for t in program['transfers']]]
    result,_,_=build_program_bundle_preparer().compile(program,layout,execution,bindings)
    blood=[f for f in result.fragments if f.plan.payload.strokes[0].liquid_class=='HighVolume_Serum_DispenseJet_Empty']
    assert len(blood)==8
    for f in blood:
        assert all(m.function_name=='Channel_Aspirate_002' for m in result.source_mapping if m.step_id==f.plan.step_id and m.native_action=='aspirate')


def test_configuration_can_override_method_and_rejects_ambiguous_priorities():
    execution={'liquid_class':'Water','pipetting':{'dispense_mode':1}}
    owner=HamiltonLiquidMethods(execution,{'tips':'ST_L.rck'})
    rule={**owner.rules[0],'liquid_class':'Site_Blood_Method','basis':'site calibrated method'}
    execution['liquid_methods']=[rule]
    assert HamiltonLiquidMethods(execution,{'tips':'ST_L.rck'}).select(('whole_blood',),'tips')[0]=='Site_Blood_Method'
    execution['liquid_methods'].append({**rule,'liquid_class':'Conflict'})
    with pytest.raises(ValueError,match='Conflicting'):
        HamiltonLiquidMethods(execution,{'tips':'ST_L.rck'}).select(('whole_blood',),'tips')


@pytest.mark.parametrize('physical_volume_known', [True, False])
def test_filtered_50ul_native_low_volume_uses_calculated_height(physical_volume_known):
    program, layout, execution, bindings = ProgramBundleFixture.inputs()
    layout['labware']['tips']['model'] = 'TIP_50ulF_L.rck'
    layout['carriers']['plates']['model'] = 'CAR_HHS_3DWP'
    layout['carriers']['plates']['track'] = '20'
    layout['labware']['target']['model'] = 'ABg_96_VB_DWP_2200ul'
    bindings[1]['position'] = 'A3'
    layout['labware']['source'] = {'model': 'ABg_96_VB_DWP_2200ul', 'carrier': 'plates', 'site': '2'}
    execution['channel'].update(id='independent-channel-1', max_volume_uL=50)
    execution['capacities_uL']['source'] = 2200
    execution['liquid_class'] = 'Tip_50ulFilter_Water_DispenseJet_Empty'
    execution['pipetting']['monitoring'] = {'liquid_level': 'capacitive', 'aspiration': 'disabled', 'submerge_depth_mm': 2}
    bindings[0]['position'] = 'A2'
    program['material_snapshots'] = [{'resolved_source':40,'resolved_target':0}, {'resolved_source':10,'resolved_target':30}]
    program['transfers'][0]['aliquots'][0]['volume_uL'] = 30
    from culsma_driver_hamilton.instruments.pipetting.aspiration.profiles import AspirationProfiles
    from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import StrokeSelection
    from culsma_driver_hamilton.assembly import build_configuration_profile
    profiles = AspirationProfiles({'layout': layout, 'execution': execution}, build_configuration_profile())
    snapshot = dict(program['material_snapshots'][0])
    if not physical_volume_known:
        snapshot['resolved_source'] = None
    selection = StrokeSelection(profiles, {'transfer_1': snapshot})
    result, _, _ = build_program_bundle_preparer().compile(program, layout, execution, bindings, aspiration=selection)
    actions = [a for a in result.fragments[0].actions if a.native_action in ('aspirate', 'dispense')]
    for action in actions:
        params = {a.name:a.value for a in action.arguments}
        assert params['liquidClass'] == 'Tip_50ulFilter_Water_DispenseJet_Empty'
        assert action.stroke.volume_uL == 30
        if action.native_action == 'aspirate':
            assert params['capacitiveLLD'] == params['liquidFollowing'] == 0
            assert ('livePolicy' in params) == (not physical_volume_known)
            assert action.function_name == ('Channel_Aspirate_002' if physical_volume_known else 'Channel_AdaptiveAspirate')
            assert params['aspirateMode'] == 0
            assert 0 <= params['liquidHeight'] < 1


@pytest.mark.parametrize('mode,suffix', [(1, 'Jet'), (3, 'Surface')])
def test_filtered_50ul_blood_method_matches_material_and_dispense_mode(mode, suffix):
    execution = {'liquid_class': 'Tip_50ulFilter_Water_DispenseJet_Empty',
                 'pipetting': {'dispense_mode': mode}}
    owner = HamiltonLiquidMethods(execution, {'tips': 'TIP_50ulF_L.rck'})
    expected = f'Tip_50ulFilter_Serum_Dispense{suffix}_Empty'
    for materials in [('whole_blood',), ('whole_blood', 'buffer', 'beads'), ('serum',), ('plasma',)]:
        assert owner.select(materials, 'tips')[0] == expected
    assert owner.select(('buffer',), 'tips')[0] == execution['liquid_class']
    assert owner.allows_capacitive('tips', expected)


def test_filtered_50ul_split_blood_strokes_keep_blood_method_in_sdk():
    program, layout, execution, bindings = ProgramBundleFixture.inputs()
    layout['labware']['tips']['model'] = 'TIP_50ulF_L.rck'
    execution['channel'].update(min_volume_uL=0.5, max_volume_uL=50)
    execution['tips']['available_positions'] = [str(i) for i in range(1, 10)]
    execution['liquid_class'] = 'Tip_50ulFilter_Water_DispenseJet_Empty'
    program['transfers'][0]['aliquots'][0]['material_types'] = ['whole_blood', 'buffer']
    result, _, _ = build_program_bundle_preparer().compile(program, layout, execution, bindings)
    actions = [a for f in result.fragments for a in f.actions if a.native_action in ('aspirate', 'dispense')]
    assert len(actions) == 4
    for action in actions:
        params = {a.name: a.value for a in action.arguments}
        assert params['liquidClass'] == 'Tip_50ulFilter_Serum_DispenseJet_Empty'
        assert action.stroke.volume_uL == 50
