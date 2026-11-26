"""Developer-authored VENUS bundles through the station job lifecycle."""
import base64
from copy import copy
from dataclasses import asdict
from hashlib import sha256
import json
import re
from types import SimpleNamespace

from ..venus.configuration.generated import generated_artifact_name
from ..venus.models import SubmitRequest
from ..models import MethodArtifact


class HamiltonNativeMaintenanceInteractor:
    max_bytes = 2 * 1024 * 1024

    def close(self):
        self.backend.close()

    def __init__(self, backend, initialization=None):
        self.backend = backend
        self.initialization = initialization

    def describe(self):
        station = self.backend.client.station()
        return {
            'mode': self.backend.client.expected_mode, 'state': station['state'],
            'methods': [m for m in station['methods'] if m.get('operation') == 'initialize']
                if self.initialization else [],
            'native_maintenance': {
                'available': self.backend.simulation_backend == 'venus' and self.backend.matching_binding(station) is not None,
                'modes': station.get('local_generated_method_modes', []) if self.backend.simulation_backend == 'venus' else [],
                'max_bundle_bytes': self.max_bytes,
                'language': 'HSL', 'runtime': 'VENUS',
                'entrypoint_suffix': '.hsl',
                'package_requirements': 'Include exact STP, layout and include dependencies; source bytes are not rewritten.',
                'log_formats': {
                    'receipt': {'media_type': 'application/json', 'text_encoding': 'utf-8'},
                    'trace': {'media_type': 'text/plain', 'text_encoding': 'cp1252'},
                },
                'completion_marker': '[CULSMA] BODY_RETURNED;',
                'scope': 'vendor_method_only', 'material_registration': False,
            },
        }

    def operation_logs(self, attempt_id, mode, description, offset=0, limit=65536, stream='receipt'):
        backend = copy(self.backend)
        backend.client = self.client({'mode': mode})
        return backend.operation_logs(attempt_id, mode, description, offset, limit, stream)

    def artifacts(self, entrypoint, files):
        if (not isinstance(entrypoint, str) or '/' in entrypoint or not entrypoint.endswith('.hsl')
                or not isinstance(files, list) or not 1 <= len(files) <= 128):
            raise ValueError('HAM_NATIVE_BUNDLE_INVALID')
        artifacts, names, total = [], set(), 0
        for item in files:
            if (not isinstance(item, dict) or set(item) != {'path', 'data_base64'}
                    or not generated_artifact_name(item['path'])
                    or item['path'].casefold() in names
                    or item['path'].casefold() in {'manifest.json', 'process.log', 'request.json', 'vendor-trace.trc'}
                    or not isinstance(item['data_base64'], str)
                    or len(item['data_base64']) > 4 * ((self.max_bytes + 2) // 3)):
                raise ValueError('HAM_NATIVE_FILE_INVALID')
            try:
                content = base64.b64decode(item['data_base64'], validate=True)
            except (ValueError, TypeError) as error:
                raise ValueError('HAM_NATIVE_FILE_ENCODING_INVALID') from error
            total += len(content)
            if total > self.max_bytes:
                raise ValueError('HAM_NATIVE_BUNDLE_TOO_LARGE')
            names.add(item['path'].casefold())
            artifacts.append(MethodArtifact(item['path'], 'application/octet-stream', content,
                                            sha256(content).hexdigest()))
        if entrypoint not in {a.name for a in artifacts}:
            raise ValueError('HAM_NATIVE_ENTRYPOINT_MISSING')
        # Preserve supplied HSL/STP bytes. VENUS analyzes dependencies at execution.
        return tuple(artifacts)

    def prepare_native(self, entrypoint, files, mode):
        if mode not in ('simulation', 'physical'):
            raise ValueError('HAM_NATIVE_MODE_REQUIRED')
        artifacts = self.artifacts(entrypoint, files)
        prepared = SimpleNamespace(mode=mode, artifacts=artifacts,
            report={'entrypoint': entrypoint, 'operation_kind': 'native_maintenance'})
        if not self.backend.validate(prepared):
            raise ValueError('HAM_NATIVE_LOCAL_HANDOFF_REQUIRED')
        method_id, digest = self.backend.identity(prepared)
        self.backend.generated_methods.publish(method_id, mode, entrypoint, artifacts)
        return {'method_id': method_id, 'bundle_sha256': digest, 'mode': mode,
                'entrypoint': entrypoint, 'files': {a.name: a.sha256 for a in artifacts},
                'state': 'prepared', 'execution_started': False,
                'vendor_validation': 'not_performed', 'material_registration': False}

    def native_identity(self, identity):
        method_id = identity.get('method_id')
        if (identity.get('mode') not in ('simulation', 'physical') or not isinstance(method_id, str)
                or not re.fullmatch(r'os-native_maintenance-[0-9a-f]{24}', method_id)
                or self.backend.generated_methods is None):
            raise ValueError('HAM_NATIVE_IDENTITY_INVALID')
        manifest = self.backend.generated_methods.read(method_id)
        value = {k: manifest[k] for k in ('entrypoint', 'files')}
        value['method_id'] = method_id
        digest = sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if identity.get('bundle_sha256') != digest or identity['mode'] != manifest['mode']:
            raise ValueError('HAM_NATIVE_IDENTITY_MISMATCH')
        return manifest

    def validate(self, identity):
        if identity.get('operation') != 'native':
            if self.initialization is None:
                raise ValueError('HAM_INITIALIZATION_UNSUPPORTED')
            return self.initialization.validate(identity)
        manifest = self.native_identity(identity)
        prepared = SimpleNamespace(mode=identity['mode'],
            report={'entrypoint': manifest['entrypoint'], 'operation_kind': 'native_maintenance'},
            artifacts=tuple(SimpleNamespace(name=n, sha256=h) for n, h in manifest['files'].items()))
        self.backend.validate(prepared)

    def client(self, identity):
        client = copy(self.backend.client)
        client.expected_mode = identity['mode']
        return client

    def request(self, request_id, identity):
        return SubmitRequest(request_id, request_id, request_id, identity['method_id'], identity['bundle_sha256'])

    def submit(self, request_id, identity):
        if identity.get('operation') != 'native':
            return self.initialization.submit(request_id, identity)
        request = self.request(request_id, identity)
        return self.result(request, identity, self.client(identity).submit(request))

    def inspect(self, request_id, identity):
        if identity.get('operation') != 'native':
            return self.initialization.inspect(request_id, identity)
        request = self.request(request_id, identity)
        return self.result(request, identity, self.client(identity).inspect(request))

    def cancel(self, request_id, identity):
        if identity.get('operation') != 'native':
            return self.initialization.cancel(request_id, identity)
        request = self.request(request_id, identity)
        return self.result(request, identity, self.client(identity).cancel(request))

    def logs(self, request_id, identity, offset=0, limit=65536, stream='receipt'):
        if identity.get('operation') != 'native':
            raise ValueError('HAM_NATIVE_REQUEST_REQUIRED')
        return self.client(identity).logs(self.request(request_id, identity), offset, limit, stream=stream)

    def result(self, request, identity, value):
        mode = identity['mode']
        if any(value.get(k) != v for k, v in asdict(request).items()) or value.get('mode') != mode:
            raise ValueError('HAM_NATIVE_RESULT_IDENTITY_INVALID')
        result = {**value, 'scope': 'vendor_method_only', 'material_registration': False}
        if value['state'] in ('accepted', 'running', 'cancelled'):
            return result
        reader = copy(self.backend)
        reader.client = self.client(identity)
        try:
            receipt = reader.read_local_receipt(request)
            if (any(receipt.get(k) != v for k, v in asdict(request).items())
                    or receipt.get('schema') != f'culsma_venus_{mode}_receipt_v1'
                    or receipt.get('mode') != mode
                    or ('files' in receipt or value['state'] == 'completed')
                    and receipt.get('files') != self.native_identity(identity)['files']):
                raise ValueError('HAM_NATIVE_RECEIPT_IDENTITY_INVALID')
        except Exception:
            if value['state'] == 'completed':
                return {**result, 'state': 'unknown', 'diagnostic': 'HAM_NATIVE_COMPLETION_UNVERIFIED'}
            return {**result, 'receipt_available': False}
        if value['state'] == 'completed' and (
                receipt.get('outcome') != 'completed' or receipt.get('initialized') is not True
                or receipt.get('simulation_requested') is not (mode == 'simulation')
                or receipt.get('physical_execution') is not (mode == 'physical')
                or receipt.get('start_requests') != 1 or receipt.get('final_run_state') != 0
                or receipt.get('vendor_cleanup_completed') is not True
                or receipt.get('native_faults') != []
                or not re.fullmatch(r'[0-9a-f]{64}', str(receipt.get('trace_sha256', '')))
                or value.get('diagnostic') != f'VENUS_{mode.upper()}_COMPLETED'):
            result.update(state='unknown', diagnostic='HAM_NATIVE_COMPLETION_UNVERIFIED')
        return {**result, 'receipt': receipt}
