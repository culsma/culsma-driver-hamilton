"""One immutable native operation; arbitrary physical methods retain unknown outcomes."""
from hashlib import sha256
from pathlib import Path
import json
from tempfile import TemporaryDirectory

class InitializationContract:
    entrypoint = 'initialize.hsl'
    @classmethod
    def files(cls):
        root = Path(__file__).parent
        return {name: (root/name).read_bytes() for name in ('initialize.hsl','initialize.stp')}

    @classmethod
    def migrate_registration(cls, method, workspace):
        """Rebuild known pre-SDK registrations from their own pinned layout."""
        legacy = {
            'initialize.hsl': '120d2fde9d1fb6e1eb356f17166fa085ad487ed41d25a8681919cb86958937f4',
            'initialize.stp': 'aab3d3f8d029ae72aeabed9a5c7f10102c73169a542e96954806bf6722695787',
        }
        files = method.get('files', {})
        layout_name = 'initialize_layout.lay'
        if (method.get('operation') != 'initialize' or method.get('mode') != 'physical'
                or method.get('backend') != 'venus' or method.get('entrypoint') != cls.entrypoint
                or set(files) != {*legacy, layout_name}
                or any(files[name] != digest for name, digest in legacy.items())):
            return method
        layout = (Path(method['directory']) / layout_name).read_bytes()
        if sha256(layout).hexdigest() != files[layout_name]:
            raise ValueError('INITIALIZATION_BUNDLE_IDENTITY_MISMATCH')
        return cls.prepare(layout, workspace, {'port': method['venus_port'],
                                              'trace_directory': method['trace_directory']})

    @classmethod
    def prepare(cls, layout, workspace, route):
        files = {**cls.files(), 'initialize_layout.lay': layout}
        hashes = {name: sha256(content).hexdigest() for name, content in files.items()}
        identity = sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
        root = Path(workspace) / 'initialization'
        directory = root / identity
        root.mkdir(parents=True, exist_ok=True)
        if not directory.exists():
            with TemporaryDirectory(dir=root) as temporary:
                staging = Path(temporary) / 'method'
                staging.mkdir()
                for name, content in files.items():
                    (staging / name).write_bytes(content)
                try:
                    staging.rename(directory)
                except OSError:
                    if not directory.is_dir():
                        raise
        for name, digest in hashes.items():
            if sha256((directory / name).read_bytes()).hexdigest() != digest:
                raise ValueError('INITIALIZATION_BUNDLE_IDENTITY_MISMATCH')
        return {
            'method_id': 'initialize-' + identity[:24], 'mode': 'physical',
            'backend': 'venus', 'operation': 'initialize',
            'directory': str(directory), 'entrypoint': cls.entrypoint,
            'files': hashes, 'venus_port': route['port'],
            'trace_directory': route['trace_directory'],
        }

    @classmethod
    def verify(cls, method):
        expected = {name:sha256(content).hexdigest() for name,content in cls.files().items()}
        files = dict(method.files)
        if (method.entrypoint != cls.entrypoint or set(files) != {*expected,'initialize_layout.lay'}
                or any(files[name] != digest for name,digest in expected.items())):
            raise ValueError('INITIALIZATION_ONLY_BUNDLE_REQUIRED')
