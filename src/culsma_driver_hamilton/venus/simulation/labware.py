"""Bind native layout geometry to the same private catalogue used for planning."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import struct

from ...interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from ...repositories.labware import BundledHamiltonLabwareRepository, FileHamiltonLabwareRepository
from ...repositories.station_labware import definition_path, station_labware_root


class ExecutionLabware:
    geometry = {'.rck', '.ctr', '.tml', '.lid'}
    graphics = {'bitmap': 'BitmapRel', '3dmodel': '3DModelRel', 'image3d': 'ImageRel'}

    def __init__(self, catalogue, destination):
        self.catalogue = catalogue.resolve()
        self.destination = destination.resolve()
        self.repository = BundledHamiltonLabwareRepository(FileHamiltonLabwareRepository(self.catalogue))
        self.codec = HamiltonNativeArchiveInteractor()
        self.files = {}
        self.pending = set()

    def rewrite(self, content, owner=None, source_directory=None):
        self.codec.validate_checksum(content)
        count = struct.unpack_from('<I', content, 4)[0]
        if not 1 <= count <= 16:
            raise ValueError('Unsupported labware archive section count')
        parts = [content[:8]]
        offset = 8
        for _ in range(count):
            section, offset = self.codec.read_section(content, offset)
            fields = dict(section.fields)
            for key, value in section.fields:
                if not value:
                    continue
                if key.lower().endswith(('.file', '.labwarefile')):
                    if PureWindowsPath(value).suffix.lower() not in self.geometry:
                        raise ValueError(f'Unsupported native labware reference: {value}')
                    path = self.materialize(value)
                    fields[key] = str(path)
                    if key + 'Rel' in fields:
                        fields[key + 'Rel'] = os.path.relpath(path, owner.parent) if owner else str(path)
                elif key.lower() in self.graphics and owner:
                    # Both native spellings resolve within the station's private asset set.
                    rel_key = self.graphics[key.lower()]
                    asset = definition_path(self.catalogue, value)
                    if not asset.is_file() and fields.get(rel_key):
                        relative = PureWindowsPath(fields[rel_key])
                        if relative.anchor or ':' in str(relative):
                            raise ValueError('Unexpected absolute labware image path')
                        candidate = source_directory.joinpath(*relative.parts).resolve()
                        if candidate.is_relative_to(self.catalogue) and candidate.is_file():
                            asset = candidate
                    fields[key] = str(asset)
                    if rel_key in fields:
                        fields[rel_key] = os.path.relpath(asset, owner.parent)
            parts.append(self.codec.write_section(replace(section, fields=tuple(fields.items()))))
        footer = content.index(b'\r\n* $$author=', offset)
        return self.codec.wrap(b''.join(parts) + content[offset:footer])

    def materialize(self, name):
        source = definition_path(self.catalogue, name)
        identity = sha256(str(PureWindowsPath(name)).casefold().encode()).hexdigest()[:32]
        target = self.destination / (identity + source.suffix.lower())
        if target in self.pending:
            raise ValueError(f'Cyclic labware reference: {name}')
        if target not in self.files:
            self.pending.add(target)
            try:
                original = self.repository.read(name)
                native = self.rewrite(original, target, source.parent)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open('xb') as out:
                    out.write(native)
                self.files[target] = {'definition': name, 'source': sha256(original).hexdigest(), 'native': sha256(native).hexdigest()}
            finally:
                self.pending.remove(target)
        return target

    @classmethod
    def prepare(cls, directory, method):
        layouts = [name for name, _ in method.files if name.lower().endswith('.lay')]
        if not layouts:
            return directory / method.entrypoint
        # Keep original, hash-verified inputs for cancellation, evidence and cover recovery.
        execution = directory / 'execution'
        execution.mkdir()
        catalog = cls(station_labware_root(), directory / 'labware')
        for name, _ in method.files:
            source, target = directory / name, execution / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if name in layouts:
                target.write_bytes(catalog.rewrite(source.read_bytes()))
            else:
                shutil.copyfile(source, target)
        report = {'layouts': {name: sha256((execution / name).read_bytes()).hexdigest() for name in layouts},
                  'definitions': {str(path.relative_to(catalog.destination)): hashes for path, hashes in catalog.files.items()}}
        (directory / 'execution-labware.json').write_text(json.dumps(report, sort_keys=True), encoding='utf-8')
        return execution / method.entrypoint
