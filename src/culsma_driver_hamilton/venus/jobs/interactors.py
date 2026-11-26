import hashlib
import json
import re
from contextlib import nullcontext
from dataclasses import asdict

from ..models import VenusExecutionError, ExecutionPort, MethodCatalogPort, SubmitRequest
from .repository import JobRepositoryPort


class SubmitJobInteractor:
    def __init__(self, jobs: JobRepositoryPort, catalog: MethodCatalogPort, admission_lock=None):
        self.jobs, self.catalog = jobs, catalog

        self.admission_lock = admission_lock

    def execute(self, request: SubmitRequest):
        if self.admission_lock is None:
            return self.admit(request)
        with self.admission_lock:
            return self.admit(request)

    def verified_method(self, request):
        for value in (request.job_id, request.run_id, request.attempt_id, request.method_id):
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
                raise VenusExecutionError("REQUEST_ID_INVALID", 400)
        if not isinstance(request.bundle_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", request.bundle_sha256):
            raise VenusExecutionError("BUNDLE_HASH_INVALID", 400)
        method = self.catalog.get(request.method_id)
        if method.bundle_sha256 != request.bundle_sha256:
            raise VenusExecutionError("BUNDLE_IDENTITY_MISMATCH")
        self.catalog.verify(method)
        return method

    def admit(self, request):
        method = self.verified_method(request)
        values = asdict(request)
        digest = hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return self.jobs.admit(values, digest, method.mode)


class CancelJobInteractor:
    def __init__(self, jobs, catalog, executor, admission_lock):
        self.jobs, self.catalog, self.executor = jobs, catalog, executor
        self.admission_lock = admission_lock

    def execute(self, request):
        with self.admission_lock:
            try:
                job = self.jobs.get(request.job_id)
            except VenusExecutionError as error:
                if error.code != 'JOB_NOT_FOUND':
                    raise
                method = SubmitJobInteractor(self.jobs, self.catalog).verified_method(request)
                values = asdict(request)
                digest = hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                return self.jobs.prevent_dispatch(values, digest, method.mode)
            if any(job[key] != value for key, value in asdict(request).items()):
                raise VenusExecutionError("JOB_ID_CONFLICT")
            if job['state'] in ('completed', 'rejected', 'cancelled'):
                return job
            if job['state'] != 'accepted':
                method = self.catalog.get(request.method_id)
                if method.bundle_sha256 != request.bundle_sha256:
                    raise VenusExecutionError('BUNDLE_IDENTITY_MISMATCH')
                self.executor.cancel(request, method)
            return self.jobs.cancel(request.job_id)


class ReadStationInteractor:
    def __init__(self, jobs: JobRepositoryPort, catalog, admission_lock=None):
        self.jobs, self.catalog = jobs, catalog

        self.admission_lock = admission_lock

    def execute(self, request):
        if self.admission_lock is None:
            return self.status()
        with self.admission_lock:
            return self.status() if request is None else self.update(request)

    def update(self, enabled):
        if type(enabled) is not bool:
            raise VenusExecutionError("PHYSICAL_PERMISSION_REQUEST_INVALID", 400)
        self.jobs.set_physical_permission(enabled)
        self.catalog.allow_physical_execution = enabled
        return self.status()

    def status(self):
        return {"schema": "culsma_hamilton_venus_station_v1", **self.jobs.station(),
                "allow_physical_execution": self.catalog.allow_physical_execution,
                "local_generated_method_modes": self.catalog.generated_modes,
                "generated_methods_available": self.catalog.generated_route is not None,
                "methods": [{"method_id": method.method_id, "bundle_sha256": method.bundle_sha256,
                             "mode": method.mode,
                             **({'backend':method.simulation_backend} if method.mode=='simulation' else {}),
                             **({'operation':method.physical_operation} if method.physical_operation else {})}
                            for method in self.catalog.methods],
                "feedback": {"unit": "method", "physical_completion": self.catalog.physical_completion_supported,
                             "automatic_retry": False, "material_registration": False}}


class ReadLogsInteractor:
    def __init__(self, jobs: JobRepositoryPort, executor: ExecutionPort):
        self.jobs, self.executor = jobs, executor

    def execute(self, request):
        job_id, offset, limit = request[:3]
        stream = request[3] if len(request) == 4 else 'receipt'
        self.jobs.get(job_id)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 65536:
            raise VenusExecutionError("LOG_CURSOR_INVALID", 400)
        if stream not in ('receipt', 'trace'):
            raise VenusExecutionError('LOG_STREAM_INVALID', 400)
        if stream == 'receipt':
            return self.executor.logs(job_id, offset, limit)
        return self.executor.logs(job_id, offset, limit, stream=stream)


class ExecutionWorkerInteractor:
    def __init__(self, jobs: JobRepositoryPort, catalog: MethodCatalogPort, executor: ExecutionPort, admission_lock=None):
        self.jobs, self.catalog, self.executor = jobs, catalog, executor
        self.admission_lock = admission_lock

    def execute_job(self, job_id):
        with self.admission_lock if self.admission_lock is not None else nullcontext():
            job = self.jobs.claim(job_id)
        if job is None:
            return False
        request = SubmitRequest(**{key: job[key] for key in SubmitRequest.__dataclass_fields__})
        try:
            method = self.catalog.get(request.method_id)
            if method.bundle_sha256 != request.bundle_sha256:
                raise VenusExecutionError("BUNDLE_IDENTITY_MISMATCH")
            self.catalog.verify(method)
        except Exception:
            self.jobs.finish(request.job_id, "rejected", "PRELAUNCH_VERIFICATION_FAILED", None)
            return True
        try:
            result = self.executor.execute(request, method)
            # Physical process status is never promoted to experimental completion.
            completion = {
                ('simulation', ''): 'VENUS_SIMULATION_COMPLETED',
                ('physical', 'initialize'): 'VENUS_INITIALIZATION_COMPLETED',
                ('physical', 'execute'): 'VENUS_PHYSICAL_COMPLETED',
            }
            confirmed = result.diagnostic == completion[(method.mode, method.physical_operation)]
            outcome = result.outcome if confirmed else "rejected" if result.outcome == "rejected" else "unknown"
            self.jobs.finish(request.job_id, outcome, result.diagnostic, result.process_returncode)
        except Exception:
            self.jobs.finish(request.job_id, "unknown", "EXECUTOR_OUTCOME_UNKNOWN", None)
        return True
