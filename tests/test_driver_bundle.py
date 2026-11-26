from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from tools.build_driver_bundle import assemble


def wheel(tmp_path, name):
    path = tmp_path / (name + '-1.0-py3-none-any.whl')
    with ZipFile(path, 'w') as archive:
        archive.writestr(name + '-1.0.dist-info/METADATA',
                         f'Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n')
    return path


def test_bundle_preserves_exact_in_process_driver(tmp_path):
    driver = wheel(tmp_path, 'culsma-driver-hamilton')
    output = tmp_path / 'bundle.zip'
    assemble(driver, output)
    with ZipFile(output) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['schema'] == 'culsma_hamilton_driver_bundle_v2'
        assert manifest['execution'] == 'in_process'
        assert manifest['os_provider'] == 'hamilton-venus'
        assert set(manifest['components']) == {'driver'}
        component = manifest['components']['driver']
        assert archive.read(component['file']) == driver.read_bytes()
        assert component['sha256'] == sha256(driver.read_bytes()).hexdigest()
        assert archive.read('requirements-driver.txt').decode().splitlines() == [component['file']]
        assert set(archive.namelist()) == {component['file'], 'manifest.json', 'requirements-driver.txt'}
    with pytest.raises(FileExistsError):
        assemble(driver, output)


def test_bundle_rejects_agent_wheel(tmp_path):
    output = tmp_path / 'bundle.zip'
    with pytest.raises(ValueError, match='Unexpected driver'):
        assemble(wheel(tmp_path, 'culsma-hamilton-agent'), output)
    assert not output.exists()
