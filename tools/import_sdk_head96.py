"""Rebuild the commissioned Head96 actions from the pinned MIT SDK."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from tools.build_deck_transport_records import bind_record
from tools.import_sdk_station import COMMIT, SOURCE_HASH, native_record_text, sdk_record

ROOT = Path(__file__).resolve().parents[1] / 'src/culsma_driver_hamilton/templates'
ARCHIVES = {
    'init': ('Controllers/VantageController', SOURCE_HASH),
    'move': ('Tools_Helper', '9211644b3bb47b2fbf1be26cd7882a31f34306c0d33223fcc9101be1f5bf7b9b'),
    'tip': ('Controllers/MPH96Controller', '25278271cb3192778aca43144cfaaabb724f781cacb24fe70422a51e7797fc2d'),
}
SOURCES = {
    'initialize': ('init', '471cc477_5b38_4e6b_9bcf4bc64bc1cfe2'),
    'align': ('move', 'd134728b_41e4_46d1_895e0a479a21333c'),
    'pick-up-96': ('tip', '882da965_e573_40a3_a4ba3d78fb862f7a'),
    'return-96-to-same-rack': ('tip', '379b3e62_c769_45b8_af8a0e313cb291ff'),
}
SEQUENCES = {'align-a1': 'seqTips50ul', 'align-a2': 'seqTips1000ulFilter', 'align-c2': 'seqTips300ul'}


def head_record(archives, action_id, guid):
    alignment = action_id in SEQUENCES
    archive, source = SOURCES['align' if alignment else action_id]
    tokens = sdk_record(archives[archive], source)
    values = {'1CommandStepFileGuid': guid}
    if alignment:
        sequence = 'ML_STAR.' + SEQUENCES[action_id]
        values.update({'3MoveDirection': '2', '3MoveType': '2', '1SequenceObject': sequence, '1SequenceName': sequence})
        # Native sequence field index 38 and HxPars variable use for a named deck sequence.
        tokens = bind_record(tokens, {}, {}, values)
        tokens[tokens.index('3')] = '3' + sequence
        tokens[-1:-1] = ['(Variables', '(-534118399', '(' + sequence, '(0', '10', 'SequenceObject', ')', ')', ')', ')']
    elif action_id == 'initialize':
        tokens = bind_record(tokens, {}, {}, values)
    else:
        values['3SequenceCounting'] = '0'
        tokens = bind_record(tokens, {'l_seqTips': 'ML_STAR.seqB4Tips'},
                             {'l_intPreAirAspirate': ('3', '0'), 'l_fltPreAspirateVolume': ('5', '0')}, values)
    return native_record_text(guid, tokens)


def import_head_methods(checkout, target):
    directory = checkout / 'sdk_method_structure/Library'
    archives = {}
    for key, (name, digest) in ARCHIVES.items():
        raw = (directory / (name + '.stp')).read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError('Unexpected SDK file ' + name)
        archives[key] = raw
    path = target / 'catalog.json'
    catalog = json.loads(path.read_text())
    for method, entry in catalog.items():
        records = [head_record(archives, action['action_id'], action['record_guid']) for action in entry['actions']]
        content = HamiltonNativeArchiveInteractor().wrap(
            ('HxCfgFile,3;\r\n\r\nConfigIsValid,Y;\r\n\r\n' + '\r\n\r\n'.join(records) + '\r\n').encode('ascii'))
        spec = next(s for s in entry['artifacts'] if s['name'].endswith('.stp'))
        (target / method / spec['name']).write_bytes(content)
        spec['sha256'] = sha256(content).hexdigest()
        entry['native_source'] = {'sdk_commit': COMMIT, 'license': 'MIT',
                                  'source_records': [SOURCES['align' if a['action_id'] in SEQUENCES else a['action_id']][1]
                                                     for a in entry['actions']]}
    path.write_text(json.dumps(catalog, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk_checkout', type=Path)
    import_head_methods(parser.parse_args().sdk_checkout, ROOT)
