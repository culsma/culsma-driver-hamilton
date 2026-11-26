"""Apply profile-declared native container settings with exact source verification."""
from hashlib import sha256
from pathlib import Path, PureWindowsPath
import os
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
    """Idempotent explicit installation; preserve the original and atomically replace."""
    root = Path(root).resolve()
    relative = PureWindowsPath(profile['container_path'])
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Relative container path required')
    target = root.joinpath(*relative.parts).resolve()
    if not target.is_relative_to(root):
        raise ValueError('Container path escapes labware directory')
    original = target.read_bytes()
    expected = profile['container_sha256']
    if sha256(original).hexdigest() == expected:
        return {'path': str(target), 'sha256': expected, 'status': 'already_applied'}
    update = profile['definition_update']
    replacement = update_container_definition(original, update['source_sha256'], update['minimum_height_mm'])
    if sha256(replacement).hexdigest() != expected:
        raise ValueError('Updated container hash differs from profile')
    backup = target.with_name(target.name + '.' + update['source_sha256'] + '.original')
    if backup.exists():
        if backup.read_bytes() != original:
            raise ValueError('Original definition backup differs')
    else:
        with backup.open('xb') as stream:
            stream.write(original)
    temporary = target.with_name(target.name + '.culsma-updating')
    with temporary.open('xb') as stream:
        stream.write(replacement)
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return {'path': str(target), 'sha256': expected, 'status': 'applied', 'backup': str(backup)}


def install(root):
    """Install all native container updates declared by the current profile bundle."""
    from ..repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
    return [install_container_definition(root, record)
            for _, record in FileHamiltonHardwareProfileRepository().family_records('aspiration')
            if 'definition_update' in record]


def main():
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--labware-root', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(install(args.labware_root), indent=2))


if __name__ == '__main__':
    main()
