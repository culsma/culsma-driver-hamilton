"""Generate MPH96 transfer wrappers from the same pinned MIT SDK as the channels."""
from hashlib import sha256
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from tools.import_sdk_station import sdk_record

ARCHIVE = '25278271cb3192778aca43144cfaaabb724f781cacb24fe70422a51e7797fc2d'
# Names also bind native HxPars variables by name.
LIQUID = 'sequence& l_seqPositions, variable mask, variable l_fltVolume, variable l_fltFixedHeight, variable l_blnLiquidFollowing, variable l_fltSubmergeDepth, variable l_intCLLD, variable l_fltRetractDistance, variable l_intMixCycles, variable l_fltMixPosition, variable l_fltMixVolume'
PICKUP = 'sequence& l_seqTips, variable mask'
METHODS = (
    ('Head96PickUp','BD0D210B_0816_4C86_A903_D6B2DF73F78B','882da965_e573_40a3_a4ba3d78fb862f7a', PICKUP),
    ('Head96PickUpPartial','BD0D210B_0816_4C86_A903_D6B2DF73F78B','532e4d60_c0d6_4f86_94222e406545ff0c', PICKUP),
    ('Head96PickUpRows','BD0D210B_0816_4C86_A903_D6B2DF73F78B','d7f0cf92_020e_432d_b3af29ee467207c8', PICKUP),
    ('Head96Aspirate','827392A0_B7E8_4472_9ED3_B45B71B5D27A','a0543635_56f9_4c0b_85507a9c1b6e3e04', LIQUID + ', variable l_strLiquidClass, variable l_intAspMode'),
    ('Head96Dispense','A48573A5_62ED_4951_9EF9_03207EFE34FB','70c6b44c_5668_4021_89bc769a0af5de43', LIQUID + ', variable l_intDispenseMode, variable l_blnUseSideTouch'),
    ('Head96Eject','2880E77A_3D6D_40FE_AF57_1BD1FE13960C','d525d897_8546_4281_9d30b0c041ec0e4d','variable mask'),
)


def import_mph96(source, target):
    from tools.import_sdk_pipetting import sdk_section
    archive = source.read_bytes()
    if sha256(archive).hexdigest() != ARCHIVE:
        raise ValueError('Unexpected MPH96 controller')
    codec = HamiltonNativeArchiveInteractor()
    header = archive[:archive.index(b'*HxPars,')-4] + (1).to_bytes(4, 'little')
    rows = []
    for name, command, guid, signature in METHODS:
        lines = [f'function {name}(device ML_STAR, {signature}) variable[] {{', 'variable result[];']
        if name.startswith('Head96PickUp'):
            lines += ['variable l_intPreAirAspirate(0), l_fltPreAspirateVolume(0);']
        if name in ('Head96PickUpPartial', 'Head96PickUpRows'):
            lines += ['variable l_arrChannelPatterns[], l_intNumberPickupSequences(1);',
                      'l_arrChannelPatterns.AddAsLast(mask);']
        lines += [f'result=ML_STAR._{command}("{guid}");', 'return(result);', '}']
        wrapper = '\n'.join(lines)
        for token in sdk_record(archive, guid):
            if token.startswith('(l_') and token[1:] not in wrapper:
                raise ValueError(f'Unbound {token} in {name}')
        for suffix, raw in [('hsl', make_hsl_artifact(name+'.hsl', lines).content),
                            ('stp', codec.wrap(header + sdk_section(archive, guid)))]:
            filename = name + '.' + suffix
            (target / filename).write_bytes(raw)
            rows.append(dict(name=filename, function=name, command_id=command, record_guid=guid,
                             parameters=['ML_STAR', *(arg.split()[-1] for arg in signature.split(', '))],
                             source='sdk_method_structure/Library/Controllers/MPH96Controller.stp',
                             source_sha256=ARCHIVE, sha256=sha256(raw).hexdigest()))
    return rows
