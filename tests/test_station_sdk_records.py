import json
from hashlib import sha256
from importlib.resources import files

import pytest

from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor


@pytest.mark.parametrize(('path', 'field', 'value'), [
    ('initialization/initialize', '1AlwaysInitialize', 'l_intInitializeAlways'),
    ('recovery/cover_unlock_once', '3LockFrontCoverState', '0')])
def test_station_method_contains_only_the_expected_sdk_step(path, field, value):
    root = files('culsma_driver_hamilton.venus')
    row = json.loads(root.joinpath('station-sdk.json').read_bytes())['methods'][path]
    hsl, stp = (root.joinpath(path + suffix).read_bytes() for suffix in ('.hsl', '.stp'))
    assert row['sha256'] == {'.hsl': sha256(hsl).hexdigest(), '.stp': sha256(stp).hexdigest()}
    assert hsl.count(b'ML_STAR._') == 1
    assert f'_{row["command"]}("{row["guid"]}")'.encode() in hsl
    if field == '1AlwaysInitialize':
        assert b'variable l_intInitializeAlways(0);' in hsl
    assert b'Copyright (c) 2026 Hamilton Company' in hsl
    HamiltonNativeArchiveInteractor().validate_checksum(stp)
    assert stp.count(b'DataDef,HxPars,') == 1
    assert f'DataDef,HxPars,3,{row["guid"]},'.encode() in stp
    assert f'"{field}",\r\n"{value}"'.encode() in stp
