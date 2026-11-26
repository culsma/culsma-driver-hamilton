"""Provision an explicitly supplied station asset directory, outside product packages."""
import argparse
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from .station_labware import definition_path, station_labware_root
from ..aspiration.definition_update import update_container_definition
from .hardware_profiles import FileHamiltonHardwareProfileRepository
from hashlib import sha256

ASSET_TYPES = {'.rck', '.ctr', '.tml', '.lid', '.bmp', '.png', '.x', '.jpg', '.jpeg', '.gltf', '.bin'}


def import_station_labware(source, destination):
    source, destination = Path(source).resolve(strict=True), Path(destination)
    if destination != station_labware_root():
        raise ValueError('Private station directory required')
    if source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError('Import source and destination must be separate')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        staged = Path(temp) / 'Labware'
        staged.mkdir()
        for item in source.rglob('*'):
            if item.suffix.lower() not in ASSET_TYPES or not item.is_file():
                continue
            if not item.resolve().is_relative_to(source):
                raise ValueError('Imported asset leaves the supplied directory')
            target = definition_path(staged, str(item.relative_to(source)))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)
        if not any(p.suffix.lower() == '.rck' for p in staged.rglob('*')):
            raise ValueError('No rack definitions in station asset set')
        for _, record in FileHamiltonHardwareProfileRepository().family_records('aspiration'):
            if 'definition_update' not in record:
                continue
            path = definition_path(staged, record['container_path'])
            if not path.exists():
                continue
            raw = path.read_bytes()
            if sha256(raw).hexdigest() != record['container_sha256']:
                update = record['definition_update']
                raw = update_container_definition(raw, update['source_sha256'], update['minimum_height_mm'])
                if sha256(raw).hexdigest() != record['container_sha256']:
                    raise ValueError('Private container revision mismatch')
                path.write_bytes(raw)
        if destination.exists():
            existing = {p.relative_to(destination) for p in destination.rglob('*') if p.is_file()}
            incoming = {p.relative_to(staged) for p in staged.rglob('*') if p.is_file()}
            if existing != incoming or any(definition_path(destination, str(p)).read_bytes() !=
                                           (staged / p).read_bytes() for p in incoming):
                raise ValueError('Existing private catalogue differs; preserve it before replacing')
        else:
            staged.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='Station assets authorized for this installation')
    args = parser.parse_args()
    print(import_station_labware(args.source, station_labware_root()))


if __name__ == '__main__':
    main()
