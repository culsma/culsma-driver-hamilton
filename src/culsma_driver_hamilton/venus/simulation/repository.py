"""Private per-attempt method snapshots and official trace capture."""
from dataclasses import asdict
from hashlib import sha256
import base64
import json
from pathlib import Path

from ..models import VenusExecutionError
from .labware import ExecutionLabware


class SimulationArtifactRepository:
    max_trace_bytes = 16 * 1024 * 1024

    def __init__(self, root):
        self.root = Path(root)

    def job_directory(self, job_id):
        return self.root / sha256(job_id.encode()).hexdigest()

    def prepare(self, request, method):
        directory = self.job_directory(request.job_id)
        directory.mkdir(parents=True, exist_ok=False)
        self.copy_method_files(directory,method)
        (directory / 'request.json').write_text(json.dumps(asdict(request)), encoding='utf-8')
        return str(ExecutionLabware.prepare(directory, method).resolve())

    def copy_method_files(self, directory, method):
        for name, digest in method.files:
            source = Path(method.directory) / name
            if source.is_symlink() or any(parent.is_symlink() for parent in source.parents):
                raise VenusExecutionError('METHOD_FILE_IDENTITY_MISMATCH')
            content = source.read_bytes()
            if sha256(content).hexdigest() != digest:
                raise VenusExecutionError('METHOD_FILE_IDENTITY_MISMATCH')
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as stream:
                stream.write(content)

    def trace(self, method, method_path):
        matches = []
        root = Path(method.trace_directory)
        needle = ('Method file ' + method_path).casefold()
        for path in root.glob(Path(method.entrypoint).stem + '_*.trc'):
            if path.is_symlink() or path.stat().st_size > self.max_trace_bytes:
                continue
            content = path.read_bytes()
            if len(content) > self.max_trace_bytes:
                continue
            text = content.decode('cp1252', errors='replace')
            if needle in text.casefold():
                matches.append((content, text))
        if len(matches) > 1:
            raise VenusExecutionError('SIMULATION_TRACE_AMBIGUOUS')
        return matches[0] if matches else None

    def save(self, request, receipt, trace=None):
        directory = self.job_directory(request.job_id)
        if trace is not None:
            (directory / 'vendor-trace.trc').write_bytes(trace)
        (directory / 'process.log').write_text(json.dumps(receipt, sort_keys=True), encoding='utf-8')

    def logs(self, job_id, offset, limit, stream='receipt'):
        if stream not in ('receipt', 'trace'):
            raise VenusExecutionError('LOG_STREAM_INVALID', 400)
        path = self.job_directory(job_id) / ('vendor-trace.trc' if stream == 'trace' else 'process.log')
        try:
            with path.open("rb") as stream:
                size = stream.seek(0, 2)
                if offset > size:
                    raise VenusExecutionError("LOG_CURSOR_INVALID", 400)
                stream.seek(offset)
                content = stream.read(limit)
        except FileNotFoundError:
            if offset:
                raise VenusExecutionError("LOG_CURSOR_INVALID", 400)
            content = b""
        # Byte cursor remains valid across partial UTF-8 characters.
        return {"offset": offset, "next_offset": offset + len(content),
                "encoding": "base64", "content": base64.b64encode(content).decode("ascii")}
