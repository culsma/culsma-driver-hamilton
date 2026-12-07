"""Per-source method choice survives ordinary, grouped and native lowering."""
from copy import deepcopy
import pytest
from culsma_driver_hamilton.operations.pipetting.liquid_methods import HamiltonLiquidMethods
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
