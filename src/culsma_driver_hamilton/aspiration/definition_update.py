"""Apply profile-declared native container settings with exact source verification."""
from hashlib import sha256
from pathlib import Path
from ..repositories.station_labware import definition_path, station_labware_root
import struct

from ..interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from ..layout_models import HamiltonNativeSection
from .geometry import number


def update_container_definition(content, source_digest, minimum_height_mm):
    """Change only MaxDepth in a verified container; preserve every other field."""
    if sha256(content).hexdigest() != source_digest:
        raise ValueError('Container definition source hash mismatch')
    archive = HamiltonNativeArchiveInteractor()
    archive.definition(content, 'CONTAINER,default')
    height = format(number(minimum_height_mm), 'f')
    count = struct.unpack_from('<I', content, 4)[0]
    sections, offset = [], 8
    for _ in range(count):
        section, offset = archive.read_section(content, offset)
        if section.name == 'CONTAINER,default':
            fields = dict(section.fields)
            if number(height) > number(fields['Depth']):
                raise ValueError('Minimum height exceeds container depth')
            fields['MaxDepth'] = height
            section = HamiltonNativeSection(section.name, section.version, tuple(fields.items()))
        sections.append(section)
    footer = content.index(b'\r\n* $$author=', offset)
    body = content[:8] + b''.join(archive.write_section(section) for section in sections) + content[offset:footer]
    result = archive.wrap(body)
    archive.definition(result, 'CONTAINER,default')
    return result


def install_container_definition(root, profile):
    """Verify a provisioned definition. Only the private importer writes geometry."""
    if Path(root).resolve() != station_labware_root():
        raise ValueError('Private station labware directory required')
    target = definition_path(station_labware_root(), profile['container_path'])
    expected = profile['container_sha256']
    if sha256(target.read_bytes()).hexdigest() != expected:
        raise ValueError('Container definition hash mismatch; provision the private station catalogue')
    return {'path': str(target), 'sha256': expected, 'status': 'already_applied'}


def install(root):
    """Verify all native container updates declared by the current profile bundle."""
    from ..repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
    return [install_container_definition(root, record)
            for _, record in FileHamiltonHardwareProfileRepository().family_records('aspiration')
            if 'definition_update' in record]


def main():
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--labware-root', type=Path, default=station_labware_root())
    args = parser.parse_args()
    print(json.dumps(install(args.labware_root), indent=2))


if __name__ == '__main__':
    main()
