from hashlib import sha256
from importlib.resources import files
import json
import re
import pytest

from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor


@pytest.mark.parametrize('method,targets', [
    ('head96-align-a1-a2', ('seqTips50ul', 'seqTips1000ulFilter')),
    ('head96-align-a2-c2', ('seqTips1000ulFilter', 'seqTips300ul')),
    ('head96-b4-pick-return', ('seqB4Tips', 'seqB4Tips')),
])
def test_head_sdk_bundle(method, targets):
    root = files('culsma_driver_hamilton').joinpath('templates')
    entry = json.loads(root.joinpath('catalog.json').read_bytes())[method]
    assert len(entry['native_source']['source_records']) == 3
    spec = next(a for a in entry['artifacts'] if a['name'].endswith('.stp'))
    raw = root.joinpath(method, spec['name']).read_bytes()
    assert sha256(raw).hexdigest() == spec['sha256']
    HamiltonNativeArchiveInteractor().validate_checksum(raw)
    rows = [(guid, json.loads(tokens)) for guid, tokens in re.findall(
        r'DataDef,HxPars,3,([^,]+),\s*(\[.*?\]);', raw.decode('ascii'), re.S)]
    assert [guid for guid, _ in rows] == [a['record_guid'] for a in entry['actions']]
    def value(tokens, key):
        return tokens[tokens.index(key) + 1]
    assert value(rows[0][1], '3AlwaysInitialize') == '0'
    for (_, tokens), target in zip(rows[1:], targets):
        assert value(tokens, '1SequenceObject') == value(tokens, '1SequenceName') == 'ML_STAR.' + target
        assert '3ML_STAR.' + target in tokens
        if 'Head96Move' in tokens:
            assert value(tokens, '3MoveType') == value(tokens, '3MoveDirection') == '2'
            assert value(tokens, '3MoveZEndMode') == '0'
        else:
            assert value(tokens, '3SequenceCounting') == '0'
            if 'Head96TipPickUp' in tokens:
                assert value(tokens, '1ChannelPattern') == '1' * 96
            else:
                assert value(tokens, '3UsePickUpPosition') == '0'
