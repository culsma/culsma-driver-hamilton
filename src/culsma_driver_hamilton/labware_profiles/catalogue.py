"""Load numeric profiles and generate a closed, product-owned geometry catalogue."""
from copy import deepcopy
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import PureWindowsPath

from .native import encode


def path_key(path):
    path = PureWindowsPath(path)
    if path.anchor or '..' in path.parts or ':' in str(path):
        raise ValueError('A catalogue identity must be relative')
    return str(path).casefold()


class LabwareProfiles:
    extensions = {'rack': '.rck', 'carrier': '.tml', 'container': '.ctr', 'cover': '.lid'}

    def __init__(self):
        self.root = files('culsma_driver_hamilton').joinpath('profiles')
        shared = json.loads(self.root.joinpath('index.json').read_bytes())
        self.index = {'records': {identity: entry for identity, entry in shared.items()
                                   if entry['path'].startswith('labware/')},
                      'legacy_aliases': json.loads(self.root.joinpath('labware-aliases.json').read_bytes())}
        self.aliases = {path_key(path): item for path, item in self.index['legacy_aliases'].items()}
        self.records = {}
        for identity, entry in self.index['records'].items():
            if len(PureWindowsPath(entry['path']).parts) != 2 or '..' in PureWindowsPath(entry['path']).parts:
                raise ValueError('Profile file must be a basename')
            raw = self.root.joinpath(*entry['path'].split('/')).read_bytes()
            if sha256(raw).hexdigest() != entry['sha256']:
                raise ValueError(f'Labware profile checksum mismatch: {identity}')
            record = json.loads(raw)
            if record['id'] != identity or record['schema'] != 'culsma_labware_geometry_v1':
                raise ValueError(f'Invalid labware profile: {identity}')
            self.records[identity] = record
        self.paths = {path_key(self.path(identity)): identity for identity in self.records}
        self.cache = {}

    def path(self, identity):
        return str(PureWindowsPath('Culsma', identity + self.extensions[self.records[identity]['kind']]))

    def identity(self, path):
        key = path_key(path)
        if key in self.paths:
            return self.paths[key]
        if key in self.aliases:
            return self.aliases[key]['model']
        raise KeyError(f'No Culsma geometry profile: {path}')

    def record(self, path):
        return deepcopy(self.records[self.identity(path)])

    def require_model(self, path, expected):
        if self.identity(path) != self.identity(expected):
            raise ValueError('Selected geometry does not match the configured labware model')

    def read(self, path):
        identity = self.identity(path)
        if identity not in self.cache:
            self.cache[identity] = encode(self.records[identity], self.path)
        return self.cache[identity]

    def matches(self, path, actual_digest, expected_digest):
        """Admit a pinned legacy identity only for its specifically migrated profile.

        This does not trust a file bearing an old name. The actual bytes must be
        the generator's output; arbitrary files and unknown legacy hashes fail.
        """
        if actual_digest == expected_digest:
            return True
        try:
            generated = sha256(self.read(path)).hexdigest()
            identity = self.identity(path)
        except KeyError:
            return False
        old = {item['sha256'] for item in self.aliases.values() if item['model'] == identity
               and item['profile_sha256'] == self.index['records'][identity]['sha256']}
        return actual_digest == generated and expected_digest in old

    def write(self, directory):
        """Materialize only generated artifacts, with a reproducible manifest."""
        manifest = {}
        for identity in sorted(self.records):
            name = self.path(identity)
            target = directory.joinpath(*PureWindowsPath(name).parts)
            raw = self.read(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            manifest[name] = sha256(raw).hexdigest()
        (directory / 'catalogue.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        return manifest
