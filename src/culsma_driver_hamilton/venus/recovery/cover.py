"""Run the pinned SDK cover-unlock step once, never replay the body."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import json
import re

from ..models import MethodDefinition
from ..simulation.interactors import VenusExecutionInteractor
from ..simulation.repository import SimulationArtifactRepository


class CoverRecoveryArtifactRepository(SimulationArtifactRepository):
    """The parent job directory already identifies this single recovery attempt."""

    def job_directory(self, job_id):
        return self.root


class VenusCoverRecoveryInteractor(VenusExecutionInteractor):
    mode = 'physical'
    schema = 'culsma_venus_cover_recovery_receipt_v1'
    completed_diagnostic = 'VENUS_COVER_UNLOCK_RETURNED'

    def require_not_cancelled(self, request):
        if hasattr(self, 'primary_runner'):
            self.primary_runner.require_not_cancelled(self.primary_request)
        else:
            super().require_not_cancelled(request)

    def verify_method(self, method):
        if method.mode != 'physical' or method.physical_operation != 'cover_unlock':
            raise ValueError('COVER_RECOVERY_METHOD_REQUIRED')
        for name in ('cover_unlock_once.hsl', 'cover_unlock_once.stp'):
            expected = (Path(__file__).parent / name).read_bytes()
            if dict(method.files).get(name) != sha256(expected).hexdigest():
                raise ValueError('COVER_RECOVERY_METHOD_CHANGED')

    def trace_completed(self, text, method_path):
        lines = self.method_trace(text, method_path)
        if not lines or any(re.search(r' - (?:error|failed|aborted|complete with error)\b|E:[A-Z][0-9]:|Method has been aborted|_Simulated|ComTrace_Simulator|Simulation mode.*(?:true|on)', line, re.I) for line in lines):
            return False
        markers = ('[COVER_RECOVERY] BEGIN', 'Front Cover: unlocked', '[COVER_RECOVERY] CALL_RETURNED',
                   '[COVER_RECOVERY] END', 'Execute method - complete;', 'End method - complete;')
        cursor = -1
        for marker in markers:
            hits = [i for i, line in enumerate(lines) if marker in line]
            if len(hits) != 1 or hits[0] <= cursor:
                return False
            cursor = hits[0]
        return True

    def cover_cleanup_failed(self, text, method_path):
        return False  # A failed recovery never recursively starts another recovery.

    @classmethod
    def recover_once(cls, parent, request, method):
        """One durable attempt; a lost reply or restart never resends load/start."""
        root = parent.artifacts.job_directory(request.job_id) / 'cover-recovery'
        outcome_path = root / 'outcome.json'
        if root.exists():
            return json.loads(outcome_path.read_text()) if outcome_path.exists() else {
                'outcome': 'unknown', 'diagnostic': 'COVER_RECOVERY_ALREADY_ATTEMPTED'}
        parent.require_not_cancelled(request)
        if parent.state(method) != 0:
            return {'outcome': 'unknown', 'diagnostic': 'VENUS_NOT_IDLE'}
        layouts = [name for name, _ in method.files if name.endswith('.lay')]
        if len(layouts) != 1:
            return {'outcome': 'unknown', 'diagnostic': 'COVER_RECOVERY_LAYOUT_UNRESOLVED'}
        # The original private snapshot, not a mutable installed layout.
        layout = parent.artifacts.job_directory(request.job_id) / layouts[0]
        content = layout.read_bytes()
        if sha256(content).hexdigest() != dict(method.files)[layouts[0]]:
            return {'outcome': 'unknown', 'diagnostic': 'COVER_RECOVERY_LAYOUT_CHANGED'}
        root.mkdir(exist_ok=False)
        source = root / 'source'
        source.mkdir()
        files = {name: (Path(__file__).parent / name).read_bytes()
                 for name in ('cover_unlock_once.hsl', 'cover_unlock_once.stp')}
        for name, digest in method.files:
            if name.lower().endswith(('.hsl', '.stp')) or name in (layouts[0], 'pipetting-monitoring.json'):
                continue
            data = (parent.artifacts.job_directory(request.job_id) / name).read_bytes()
            if sha256(data).hexdigest() != digest:
                raise ValueError('COVER_RECOVERY_DEPENDENCY_CHANGED')
            files[name] = data
        files['test11_testing_deck.lay'] = content
        for name, data in files.items():
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_bytes(data)
        hashes = tuple((name, sha256(data).hexdigest()) for name, data in files.items())
        recovery = MethodDefinition('cover-unlock', sha256(json.dumps(hashes).encode()).hexdigest(), 'physical',
            str(source), 'cover_unlock_once.hsl', hashes, venus_port=method.venus_port,
            trace_directory=method.trace_directory, physical_operation='cover_unlock')
        child = replace(request, job_id='cover-' + sha256(request.job_id.encode()).hexdigest(),
                        method_id=recovery.method_id, bundle_sha256=recovery.bundle_sha256)
        runner = cls(parent.api, CoverRecoveryArtifactRepository(root / 'execution'),
                     timeout=parent.timeout, interval=parent.interval, clock=parent.clock, sleep=parent.sleep)
        runner.lifecycle_lock = parent.lifecycle_lock
        runner.primary_runner, runner.primary_request = parent, request
        result = runner.execute(child, recovery)
        value = {'outcome': result.outcome, 'diagnostic': result.diagnostic,
                 'job_id': child.job_id, 'physical_cover_position': 'not_observed'}
        outcome_path.write_text(json.dumps(value), encoding='utf-8')
        return value
