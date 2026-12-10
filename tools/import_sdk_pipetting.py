"""Regenerate our 1 mL method libraries from the pinned Hamilton MIT SDK archive."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import struct

from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor

COMMIT = '842145551fbea9bb3dfebf7d71a2380fae155532'
ARCHIVE = '3495538bb3d907600d386cc55a7715a259dc101f8e265f6727b5515aacb05b8b'
ROOT = Path(__file__).resolve().parents[1] / 'src/culsma_driver_hamilton/instruments/pipetting/sdk'
# Parameters here form the driver ABI consumed by HamiltonTransferFragmentInteractor.
COMMON = 'channelVariable sequenceCounting channelUse'
LIQUID = 'volumeArray channelVariable liquidClass sequenceCounting channelUse'
METHODS = (
    ('Prep_Initialize_002', '1C0C0CB0_7C87_11D3_AD83_0004ACB1DCB2', 'f29578c9_e9d7_48bf_b5a977c86d4cc943', 'initializeAlways'),
    ('Channel_TipPickUp_001', '541143FA_7FA2_11D3_AD85_0004ACB1DCB2', 'dcd699f7_ffbc_4f58_b023f6942995c855', 'tipSequence ' + COMMON),
    ('Channel_Aspirate_002', '541143F5_7FA2_11D3_AD85_0004ACB1DCB2', '8a73d258_6ca0_436b_a63351b9d91b913a',
     'aspirateSequence ' + LIQUID + ' aspirateMode capacitiveLLD pressureLLD liquidFollowing mixCycles touchOff submergeDepth liquidHeight maxLLdDifference mixPosition mixVolume airTransportRetractDist aspPosAboveTouch'),
    ('Channel_Dispense_002', '541143F8_7FA2_11D3_AD85_0004ACB1DCB2', 'edbb536e_b33c_4feb_b80c05c02788247b',
     'dispenseSequence ' + LIQUID + ' dispenseMode capacitiveLLD liquidFollowing mixCycles zMoveAfterStep touchOff sideTouch submergeDepth liquidHeight mixPosition mixVolume dispPositionAboveTouch airTransportRetractDist'),
    ('Channel_TipOrNeedleEject_001', '541143FC_7FA2_11D3_AD85_0004ACB1DCB2', '6eafca68_ef45_4711_a2f6fb62e41eb710', 'wasteSequence ' + COMMON + ' useDefaultWaste'),
)
ARRAYS = {
    'AspMode': 'aspirateMode', 'CLLD': 'capacitiveLLD', 'DispenseMode': 'dispenseMode',
    'FixedHeight': 'liquidHeight', 'LiquidClass': 'liquidClass', 'LiquidFollowing': 'liquidFollowing',
    'MaxHeightDifference': 'maxLLdDifference', 'MixCycles': 'mixCycles', 'MixPosition': 'mixPosition',
    'MixVolume': 'mixVolume', 'PLLD': 'pressureLLD', 'RetractDistance': 'airTransportRetractDist',
    'SubmergeDepth': 'submergeDepth', 'TouchOff': 'touchOff', 'Volumes': 'volumeArray.GetAt(index)',
}


def bind_dispense_liquid_class(record: bytes) -> bytes:
    """Make all 16 SDK channel settings refer to the HSL liquid-class argument."""
    codec = HamiltonNativeArchiveInteractor()
    name, offset = codec.read_string(record, 0)
    version, count = struct.unpack_from('<HI', record, offset)
    offset += 6
    tokens = []
    for _ in range(count):
        token, offset = codec.read_string(record, offset)
        tokens.append(token)
    if offset != len(record) or version != 3 or tokens.count('3SameLiquid') != 1:
        raise ValueError('Unexpected SDK dispense record')
    same_liquid = tokens.index('3SameLiquid') + 1
    names = [i+1 for i, key in enumerate(tokens) if key == '1LiquidName']
    if tokens[same_liquid] != '1' or len(names) != 16 or any(tokens[i] for i in names):
        raise ValueError('Expected SDK dispense to inherit the aspirated liquid class')
    tokens[same_liquid] = '0'
    for i in names:
        tokens[i] = 'l_strDispenseLiquid'

    # HxPars stores both the field values and a reverse index of variable uses.
    # Each path selects LiquidName in the corresponding 1-based channel record.
    start = tokens.index('(Variables') + 1
    if tokens[start] != '(-534118398':
        raise ValueError('Unexpected SDK variable index')
    uses = ['(l_strDispenseLiquid']
    for channel in range(1, 17):
        uses.extend(['(' + str(channel-1), '30', '-534183936', '31', str(channel), '12', 'LiquidName', ')'])
    uses.append(')')
    tokens[start+1:start+1] = uses
    return (codec.write_string(name) + struct.pack('<HI', version, len(tokens))
            + b''.join(codec.write_string(token) for token in tokens))


def sdk_section(archive, guid):
    sections = list(re.finditer(rb'\x2aHxPars,[0-9a-f_]{35}(?=\x03\x00)', archive))
    starts = [m.start() for m in sections]
    index = [m.group()[8:].decode() for m in sections].index(guid)
    end = (starts + [archive.rindex(b'\r\n* $$author=')])[index + 1]
    return archive[starts[index]:end]


def step_record(archive, guid):
    """Extract a whole section at verified boundaries of the pinned binary."""
    if sha256(archive).hexdigest() != ARCHIVE:
        raise ValueError('Unexpected upstream controller')
    record = sdk_section(archive, guid)
    # The SDK selects OptimizeAll (1). Culsma uses an explicit single-channel
    # pattern with profile.channel_use == 2. Preserve that commissioned setting.
    key = b'\x173Optimizing channel use\x011'
    if guid != METHODS[0][2]:
        if record.count(key) != 1:
            raise ValueError('Unexpected channel selection field')
        record = record.replace(key, key[:-1] + b'2')
    if guid == 'edbb536e_b33c_4feb_b80c05c02788247b':
        record = bind_dispense_liquid_class(record)
    return record


def make_wrapper(function, command, guid, params, record):
    parameters = ['device ML_STAR']
    for param in params:
        if param.endswith('Sequence'):
            parameters.append('sequence& ' + param)
        elif param == 'volumeArray':
            parameters.append('variable volumeArray[]')
        else:
            parameters.append('variable ' + param)
    lines = ['// Culsma adapter for the Hamilton VENUS SDK STAR 1 mL native record.',
             f'function {function}(' + ', '.join(parameters) + ') variable[]', '{', 'variable result[];']
    bindings = set(x.decode() for x in re.findall(rb'l_[A-Za-z0-9_]+', record))
    sequence = next((p for p in params if p.endswith('Sequence')), None)
    sequences = sorted(bindings & {'l_seqTips', 'l_seqPositions'})
    lines.extend(f'sequence {name};' for name in sequences)
    scalars = {'l_strChPattern':'channelVariable', 'l_intProgressSequence':'sequenceCounting',
               'l_intThreshold':'30', 'l_blnADCEnable':'0', 'l_blnTouchOff':'sideTouch',
               'l_strDispenseLiquid':'liquidClass', 'l_blnMADEnabled':'0'}
    for name in sorted(bindings & scalars.keys()):
        lines.append(f'variable {name}({scalars[name]});')
    arrays = {f'l_arr{k}':v for k,v in ARRAYS.items()}
    arrays['l_arrTouchOffHeight'] = 'aspPosAboveTouch' if 'aspirateMode' in params else 'dispPositionAboveTouch'
    used = sorted(bindings & arrays.keys())
    if bindings - set(used) - scalars.keys() - set(sequences):
        raise ValueError('Unmapped SDK binding')
    if used:
        lines += [f'variable {name}[];' for name in used]
        lines.append('variable index(0);')
    # VENUS requires every local declaration before the first executable statement.
    lines.extend(f'{name} = {sequence};' for name in sequences)
    if 'l_blnMADEnabled' in bindings:
        lines += ['#ifdef CULSMA_MAD_1000UL', 'l_blnMADEnabled = 1;', '#endif']
    if used:
        lines.append('for(index=0;index<volumeArray.GetSize();index++) {')
        lines += [f'  {name}.AddAsLast({arrays[name]});' for name in used]
        lines += ['}']
    lines += [f'result = ML_STAR._{command}("{guid}");','return(result);','}']
    return make_hsl_artifact(function + '.hsl', lines).content


def import_steps(source, target):
    archive = source.read_bytes()
    codec = HamiltonNativeArchiveInteractor()
    codec.validate_checksum(archive)
    rows = []
    for function, command, guid, parameter_list in METHODS:
        params = parameter_list.split()
        record = step_record(archive, guid)
        # Method properties followed by exactly one HxPars section.
        first = archive.index(b'*HxPars,')
        body = archive[:first-4] + (1).to_bytes(4,'little') + record
        for suffix, content in (('.hsl', make_wrapper(function, command, guid, params, record)),
                                ('.stp', codec.wrap(body))):
            name = function + suffix
            (target / name).write_bytes(content)
            rows.append(dict(name=name, function=function, command_id=command, record_guid=guid,
                             parameters=['ML_STAR', *params], sha256=sha256(content).hexdigest()))
    from tools.import_sdk_adaptive import import_adaptive
    rows.extend(import_adaptive(archive, target, (source.parents[1] / 'Tools_Helper.hsi').read_bytes()))
    firmware = source.parents[1] / 'Firmware_Helper.stp'
    archive = firmware.read_bytes()
    digest = sha256(archive).hexdigest()
    if digest != 'f721d88573e583bb79dab3f99741837cbb1bde35f4fc7ce18c3e93e99d6c5d09':
        raise ValueError('Unexpected upstream firmware helper')
    codec.validate_checksum(archive)
    guid = 'e9d1ea3b_d2ab_41b4_a25e9d1bea2c5972'
    record = sdk_section(archive, guid)
    header = archive[:archive.index(b'*HxPars,')-4]
    wrapper = Path(__file__).with_name('vantage_traverse.hsl.in').read_text().splitlines()
    for suffix, content in (('.hsl', make_hsl_artifact('MountedTraverse.hsl', wrapper).content),
                            ('.stp', codec.wrap(header + (1).to_bytes(4, 'little') + record))):
        name = 'MountedTraverse' + suffix
        (target / name).write_bytes(content)
        rows.append(dict(name=name, function='MountedTraverse', parameters=['ML_STAR', 'destination', 'channelMask', 'height'],
                         command_id='1FB5DA01_3ACB_11d4_AE1F_0004ACB1DCB2', record_guid=guid,
                         source='sdk_method_structure/Library/Firmware_Helper.stp', source_sha256=digest,
                         sha256=sha256(content).hexdigest()))
    from tools.import_sdk_mph96 import import_mph96
    rows.extend(import_mph96(source.with_name('MPH96Controller.stp'), target))
    rows.append(dict(name='LICENSE.txt',sha256=sha256((target/'LICENSE.txt').read_bytes()).hexdigest()))
    manifest = {'repository':'https://github.com/hamilton-software/venus-python-sdk','commit':COMMIT,
                'source':'sdk_method_structure/Library/Controllers/Channel1mLController.stp',
                'source_sha256':ARCHIVE,'files':rows}
    raw = (json.dumps(manifest, indent=2)+'\n').encode()
    (target / 'provenance.json').write_bytes(raw)
    return sha256(raw).hexdigest()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    print(import_steps(parser.parse_args().source, ROOT))
