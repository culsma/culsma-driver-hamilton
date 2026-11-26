from hashlib import sha256
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.assembly import build_configuration_profile
from culsma_driver_hamilton.aspiration.definition_update import install_container_definition
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from culsma_driver_hamilton.layout_models import HamiltonNativeSection
from culsma_driver_hamilton.repositories.import_labware import import_station_labware
from culsma_driver_hamilton.repositories.station_labware import definition_path, station_labware_root
from culsma_driver_hamilton.venus.simulation.labware import ExecutionLabware
from culsma_driver_hamilton.venus.simulation.repository import SimulationArtifactRepository


def archive(section, fields):
    codec = HamiltonNativeArchiveInteractor()
    head = bytes.fromhex('0300010001000000')
    return codec.wrap(head + codec.write_section(HamiltonNativeSection(section, 1, tuple(fields.items()))))


@pytest.fixture
def station(tmp_path, monkeypatch):
    root = tmp_path.resolve() / 'CulsmaOS/windows-preview/hamilton/Labware'
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path.resolve()))
    monkeypatch.setenv('CULSMA_HAMILTON_PRIVATE_LABWARE', str(root))
    monkeypatch.setenv('CULSMA_HAMILTON_LABWARE_ROOT', str(tmp_path/'shared'))
    return root


def test_only_private_inputs(station, tmp_path):
    source = tmp_path / 'supplied'
    source.mkdir()
    (source / 'plate.rck').write_bytes(archive('RECTRACK,default', {'Cntr.1.file': 'well.ctr'}))
    (source / 'well.ctr').write_bytes(archive('CONTAINER,default', {'MaxDepth': '1'}))
    (source / 'method.hsl').write_text('excluded')
    assert station_labware_root() == station
    assert import_station_labware(source, station) == station
    assert import_station_labware(source, station) == station
    assert not (station / 'method.hsl').exists()
    with pytest.raises(ValueError):
        import_station_labware(source, source)
    with pytest.raises(ValueError):
        install_container_definition(source, {})
    (source / 'well.ctr').write_bytes(b'changed')
    with pytest.raises(ValueError):
        import_station_labware(source, station)
    shutil.rmtree(source)
    assert build_configuration_profile().exporter.repository.read('well.ctr') == (station/'well.ctr').read_bytes()
    publisher = tmp_path/'methods'
    publisher.mkdir()
    raw = archive('DECKLAY,ML_STAR', {'Labware.1.File': 'plate.rck'})
    (publisher / 'deck.lay').write_bytes(raw)
    (publisher / 'main.hsl').write_bytes(b'example')
    files = [(p.name,sha256(p.read_bytes()).hexdigest()) for p in publisher.iterdir()]
    repo = SimulationArtifactRepository(tmp_path/'jobs')
    from culsma_driver_hamilton.venus.models import SubmitRequest
    request = SubmitRequest('job','run','attempt','method','digest')
    target = Path(repo.prepare(request, SimpleNamespace(directory=publisher, files=files, entrypoint='main.hsl')))
    job = repo.job_directory('job')
    assert target.parent == job/'execution' and (job/'deck.lay').read_bytes() == raw
    codec = HamiltonNativeArchiveInteractor()
    rack = Path(codec.definition((target.parent/'deck.lay').read_bytes(),'DECKLAY,ML_STAR')['Labware.1.File'])
    well = Path(codec.definition(rack.read_bytes(), 'RECTRACK,default')['Cntr.1.file'])
    assert rack.parent == well.parent == job/'labware'
    assert codec.definition(well.read_bytes(), 'CONTAINER,default')['MaxDepth'] == '1'


def test_path_and_transitive_references(station, tmp_path):
    station.mkdir(parents=True)
    for invalid in ('../well.ctr', r'C:\outside.ctr', r'\outside.ctr', 'file:ads', 'NUL'):
        with pytest.raises(ValueError):
            definition_path(station, invalid)
    rack = archive('RECTRACK,default', {'Cntr.1.file': 'cycle.rck'})
    (station/'cycle.rck').write_bytes(rack)
    native = ExecutionLabware(station, tmp_path/'output')
    with pytest.raises(ValueError, match='Cyclic'):
        native.materialize('cycle.rck')
    with pytest.raises(ValueError):
        native.rewrite(archive('DECKLAY,ML_STAR', {'Labware.1.File': '../external.rck'}))
    with pytest.raises(ValueError):
        native.rewrite(archive('DECKLAY,ML_STAR', {'Labware.1.File': 'external.exe'}))
