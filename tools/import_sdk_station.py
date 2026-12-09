"""Build one-action station methods from the pinned MIT VANTAGE controller."""
import argparse
import json
import struct
from hashlib import sha256
from pathlib import Path

from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor

SOURCE = 'sdk_method_structure/Library/Controllers/VantageController.stp'
SOURCE_HASH = 'a2e4747ec2ff49e9a6ebcdb4fff0d46b6aec4477e19d699ca213f9ddc40e045f'
COMMIT = '842145551fbea9bb3dfebf7d71a2380fae155532'
ROOT = Path(__file__).resolve().parents[1] / 'src/culsma_driver_hamilton/venus'
# status_init reads forceInit; preserve the commissioned default of zero.
ACTIONS = {
    'initialization/initialize': ('7ff62e86_32ee_4990_958981e3c7eca73d',
                                 '1C0C0CB0_7C87_11D3_AD83_0004ACB1DCB2'),
    'recovery/cover_unlock_once': ('5a58a939_4afd_4660_b70de40c650433cc',
                                   '2931977C_E32F_4471_8B68_F31ED1A866F5'),
}


def sdk_record(archive, guid):
    codec = HamiltonNativeArchiveInteractor()
    marker = codec.write_string('HxPars,' + guid)
    if archive.count(marker) != 1:
        raise ValueError('Expected one SDK record for ' + guid)
    offset = archive.index(marker) + len(marker)
    version, size = struct.unpack_from('<HI', archive, offset)
    if version != 3:
        raise ValueError('Unexpected SDK record version')
    offset += 6
    tokens = []
    for _ in range(size):
        token, offset = codec.read_string(archive, offset)
        tokens.append(token)
    return tokens


def native_record_text(guid, tokens):
    lines = [f'DataDef,HxPars,3,{guid},', '[', ',\r\n'.join(
        json.dumps(token) for token in tokens), '];']
    return '\r\n'.join(lines)


def station_source(name, command, guid, license_text):
    if name == 'initialize':
        layout = 'initialize_layout.lay'
        variables = ['variable l_intInitializeAlways(0);']
        before = '[CULSMA] INITIALIZE_REQUEST;'
        after = ['[CULSMA] INITIALIZE_RETURNED;', '[CULSMA] BODY_RETURNED;']
    elif name == 'cover_unlock_once':
        layout = 'test11_testing_deck.lay'
        variables = []
        before = '[COVER_RECOVERY] BEGIN'
        after = ['[COVER_RECOVERY] CALL_RETURNED', '[COVER_RECOVERY] END']
    else:
        raise ValueError('Unknown station action ' + name)
    return make_hsl_artifact(name + '.hsl', [
        *(f'// {line}' for line in license_text.splitlines()),
        f'global device ML_STAR ("{layout}", "ML_STAR", hslTrue);',
        'variable stepResults[];', *variables, 'namespace _Method { method main() void {',
        f'Trace("{before}");', f'stepResults=ML_STAR._{command}("{guid}");',
        *(f'Trace("{marker}");' for marker in after), '} }',
    ]).content


def import_station_methods(checkout, target):
    archive = (checkout / SOURCE).read_bytes()
    if sha256(archive).hexdigest() != SOURCE_HASH:
        raise ValueError('Unexpected VANTAGE SDK controller')
    codec = HamiltonNativeArchiveInteractor()
    codec.validate_checksum(archive)
    entries = {}
    for path, (guid, command) in ACTIONS.items():
        base = target / path
        base.parent.mkdir(parents=True, exist_ok=True)
        tokens = sdk_record(archive, guid)
        record = native_record_text(guid, tokens)
        stp = codec.wrap(('HxCfgFile,3;\r\n\r\nConfigIsValid,Y;\r\n\r\n' + record + '\r\n').encode('ascii'))
        output = {'.stp': stp, '.hsl': station_source(base.name, command, guid, (checkout / 'LICENSE').read_text())}
        for suffix, content in output.items():
            base.with_suffix(suffix).write_bytes(content)
        entries[path] = {'guid': guid, 'command': command,
                         'sha256': {k: sha256(v).hexdigest() for k, v in output.items()}}
    provenance = {'source': SOURCE, 'source_sha256': SOURCE_HASH, 'commit': COMMIT,
                  'repository': 'https://github.com/hamilton-software/venus-python-sdk',
                  'license': 'MIT', 'methods': entries}
    (target / 'station-sdk.json').write_text(json.dumps(provenance, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk_checkout', type=Path)
    import_station_methods(parser.parse_args().sdk_checkout, ROOT)
