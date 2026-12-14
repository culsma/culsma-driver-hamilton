"""Generate a live-source adapter from the same pinned MIT SDK records."""
from hashlib import sha256
from pathlib import Path

from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor


SIMULATION_HELPER_SHA256 = '3b3719c93928b0e50eba35dd80f2201d10c868bd5a0830a0023b65124ced59fc'


def import_adaptive(archive, target, simulation_helper):
    if sha256(simulation_helper).hexdigest() != SIMULATION_HELPER_SHA256:
        raise ValueError('Unexpected upstream liquid-level simulation helper')
    from tools.import_sdk_pipetting import METHODS, make_wrapper, sdk_section, step_record
    name = 'Channel_AdaptiveAspirate'
    _, command, guid, parameters = METHODS[2]
    params = parameters.split() + ['livePolicy']
    record = step_record(archive, guid)
    wrapper = make_wrapper(name, command, guid, params, record).decode('ascii').splitlines()
    wrapper = [line for line in wrapper if not line.startswith('// $$author=')]
    declarations = '''variable l_intSensitivityCLLD(1), l_intSensitivityPLLD(0);
variable l_arrLiquidClasses[];
variable detectionResult[], levelResult[], choice[];
variable channel, position(1), active, raw, count, ordinal, matches, entry;
variable x, y, bottom, angle, surface;
sequence detectedPositions;'''.splitlines()
    at = wrapper.index('l_seqPositions = aspirateSequence;')
    wrapper[at:at] = declarations
    at = next(i for i, line in enumerate(wrapper) if line.startswith('result = ML_STAR.'))
    body = '''for(index=0;index<16;index++) { l_arrLiquidClasses.AddAsLast(liquidClass); }
// Pinned SDK detectLiquidLevel recipe: volume=0, native mode=2,
// submergeDepth=-5, liquidFollowing=0. Do not equate this with a normal draw.
detectionResult=ML_STAR._541143F5_7FA2_11D3_AD85_0004ACB1DCB2("4025da5c_4ce7_4215_8284213055da5c3c");
if(detectionResult.GetSize()<3) { ErrRaise(101,"Missing liquid detection receipt"); }
raw=detectionResult.GetAt(2);
Trace("[CULSMA_ASPIRATION] DETECT value=",raw);
StepReturn::SetFieldDelimiterEx(ML_STAR); StepReturn::SetBlockDelimiterEx(ML_STAR);
levelResult=ML_STAR._9FB6DFE0_4132_4d09_B502_98C722734D4C("b18306a3_37e7_4487_acf2d0e4eaeba4b3");
if(levelResult.GetSize()<3) { ErrRaise(101,"Missing liquid surface receipt"); }
Trace("[CULSMA_ASPIRATION] SURFACE value=",levelResult.GetAt(2));
detectedPositions=aspirateSequence;
for(channel=0;channel<8;channel++) {
    active=StrLeft(StrRight(channelVariable,8-channel),1);
    if(active=="1") {
        matches=0;
        count=StepReturn::GetNumberOfPositions(raw);
        for(ordinal=1;ordinal<=count;ordinal++) {
            entry=StepReturn::GetPositionFromNum(ordinal,raw);
            if(StepReturn::GetPosition(entry,raw)==channel+1) {
                matches++;
                if(StepReturn::GetMainError(entry,raw)!=0) { ErrRaise(101,"Liquid detection failed before aspiration"); }
            }
        }
        if(matches!=1) { ErrRaise(101,"Missing active-channel liquid detection result"); }
        detectedPositions.SetCurrentPosition(position);
        DevGetLabwarePositionEx(ML_STAR,SeqGetLabwareId(detectedPositions),SeqGetPositionId(detectedPositions),x,y,bottom,angle);
        surface=LiveAspirationSurface(StepReturn::GetLastLiquidLevel(channel+1,levelResult.GetAt(2)),bottom,GetSimulationMode());
        choice=LiveAspirationChoice(livePolicy,surface);
        l_arrAspMode.SetAt(channel,0);
        if(choice.GetAt(0)==2 || choice.GetAt(0)==3) { l_arrAspMode.SetAt(channel,2); }
        l_arrCLLD.SetAt(channel,0); l_arrLiquidFollowing.SetAt(channel,0);
        if(choice.GetAt(0)==1 || choice.GetAt(0)==3) { l_arrCLLD.SetAt(channel,1); l_arrLiquidFollowing.SetAt(channel,1); }
        l_arrFixedHeight.SetAt(channel,choice.GetAt(1)); l_arrSubmergeDepth.SetAt(channel,choice.GetAt(2));
        // SDK mode parameters require integer variants, unlike parsed geometry values.
        l_arrTouchOff.SetAt(channel,0);
        if(choice.GetAt(3)==1) { l_arrTouchOff.SetAt(channel,1); }
        l_arrTouchOffHeight.SetAt(channel,choice.GetAt(4));
        Trace("[CULSMA_ASPIRATION] SELECT channel=",channel+1," surface_mm=",surface," estimated_source_ul=",choice.GetAt(5)," mode=",choice.GetAt(0)," height_mm=",choice.GetAt(1)," immersion_mm=",choice.GetAt(2));
        position++;
    }
}
// After the SDK detection receipt, execute the requested draw exactly once.
// This command sequence alone does not measure physical volume recovery.
l_seqPositions=aspirateSequence;'''.splitlines()
    wrapper[at:at] = body
    helpers = Path(__file__).with_name('adaptive_aspiration.hsl.in').read_text().splitlines()
    source = make_hsl_artifact(name + '.hsl', helpers + wrapper).content
    codec = HamiltonNativeArchiveInteractor()
    header = archive[:archive.index(b'*HxPars,') - 4]
    records = [record, step_record(archive, '4025da5c_4ce7_4215_8284213055da5c3c'),
               sdk_section(archive, 'b18306a3_37e7_4487_acf2d0e4eaeba4b3')]
    rows = []
    for suffix, content in (('.hsl', source), ('.stp', codec.wrap(header + len(records).to_bytes(4, 'little') + b''.join(records)))):
        filename = name + suffix
        (target / filename).write_bytes(content)
        rows.append(dict(name=filename, function=name, command_id=command, record_guid=guid,
                         parameters=['ML_STAR', *params], sha256=sha256(content).hexdigest()))
        if suffix == '.hsl':
            rows[-1]['simulation_behavior'] = dict(
                source='sdk_method_structure/Library/Tools_Helper.hsi',
                source_sha256=SIMULATION_HELPER_SHA256,
                function='TOOLS_HELPER::GetLLDFromChannels',
                height_from_bottom_mm=10, physical_measurement=False)
    return rows
