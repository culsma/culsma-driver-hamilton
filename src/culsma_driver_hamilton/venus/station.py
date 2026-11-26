"""In-process VENUS execution used by the CulsmaOS station."""
from dataclasses import asdict
from hashlib import sha256
from math import isfinite
from pathlib import Path
from threading import Lock, Thread
import time

from .adapters.venus import VenusLocalApiAdapter
from .configuration.generated import GeneratedMethodRepository
from .configuration.interactors import MethodCatalogInteractor
from .configuration.repository import ArtifactRepository
from .initialization.interactors import VenusInitializationInteractor
from .jobs.interactors import CancelJobInteractor, ExecutionWorkerInteractor, ReadLogsInteractor, ReadStationInteractor, SubmitJobInteractor
from .jobs.repository import SQLiteJobRepository
from .models import VenusExecutionError
from .simulation.interactors import ExecutionRoutingInteractor, VenusPhysicalExecutionInteractor, VenusSimulationInteractor
from .simulation.repository import SimulationArtifactRepository


class VenusStation:
    def __init__(self, workspace, settings, api=None):
        api = api or VenusLocalApiAdapter()
        self.lock = Lock()
        self.generated_methods = GeneratedMethodRepository(workspace / 'generated-methods')
        self.catalog = MethodCatalogInteractor(ArtifactRepository(), settings, self.generated_methods)
        self.jobs = SQLiteJobRepository(workspace / 'jobs' / 'jobs.sqlite3')
        self.catalog.allow_physical_execution = self.jobs.physical_permission(self.catalog.allow_physical_execution)
        artifacts = SimulationArtifactRepository(workspace / 'jobs' / 'executions')
        executor = ExecutionRoutingInteractor(
            artifacts, VenusSimulationInteractor(api, artifacts, timeout=1800),
            initialization=VenusInitializationInteractor(api, artifacts, timeout=1800),
            physical=VenusPhysicalExecutionInteractor(api, artifacts, timeout=1800),
        )
        self.admit = SubmitJobInteractor(self.jobs, self.catalog)
        self.worker = ExecutionWorkerInteractor(self.jobs, self.catalog, executor, self.lock)
        self.cancel = CancelJobInteractor(self.jobs, self.catalog, executor, self.lock)
        self.status = ReadStationInteractor(self.jobs, self.catalog, self.lock)
        self.read_logs = ReadLogsInteractor(self.jobs, executor)
        self.settings = settings
        self.threads = []

    def wait_for_execution(self):
        with self.lock:
            threads = tuple(self.threads)
        for thread in threads:
            thread.join()

    def configure(self, settings):
        with self.lock:
            if settings == self.settings:
                return
            if self.jobs.station()['state'] != 'ready':
                raise VenusExecutionError('STATION_RESERVED')
            catalog = MethodCatalogInteractor(ArtifactRepository(), settings, self.generated_methods)
            catalog.allow_physical_execution = self.jobs.physical_permission(catalog.allow_physical_execution)
            self.catalog = self.admit.catalog = self.worker.catalog = self.cancel.catalog = self.status.catalog = catalog
            self.settings = settings

    def submit(self, request, mode):
        with self.lock:
            # Validate the selected route before admitting a new operation.
            if self.catalog.get(request.method_id).mode != mode:
                raise VenusExecutionError('EXECUTION_MODE_REQUIRED')
            record, admitted = self.admit.execute(request)
            if admitted:
                self.threads = [thread for thread in self.threads if thread.is_alive()]
                thread = Thread(target=self.worker.execute_job, args=(request.job_id,),
                                name='hamilton-venus', daemon=False)
                thread.start()
                self.threads.append(thread)
            return record


class VenusStationClient:
    """Call the local station directly using the driver's existing receipt contract."""
    def __init__(self, station, expected_mode):
        self.runtime = station
        self.expected_mode = expected_mode

    def submit(self, request):
        return self.runtime.submit(request, self.expected_mode)

    def inspect(self, request):
        return self.validate_job(self.runtime.jobs.get(request.job_id), asdict(request))

    def inspect_operation(self, attempt_id):
        suffix = sha256(attempt_id.encode()).hexdigest()
        return self.validate_job(self.runtime.jobs.get('job-' + suffix), {
            'job_id': 'job-' + suffix, 'run_id': 'operation-' + suffix, 'attempt_id': attempt_id,
        })

    def validate_job(self, result, identity):
        if result['mode'] != self.expected_mode or any(result.get(key) != value for key, value in identity.items()):
            raise VenusExecutionError('JOB_ID_CONFLICT')
        return result

    def wait(self, request, timeout=30, interval=0.1):
        if not isfinite(timeout) or timeout < 0 or not isfinite(interval) or interval <= 0:
            raise ValueError('Invalid wait settings')
        deadline = time.monotonic() + timeout
        while True:
            result = self.inspect(request)
            if result['state'] not in ('accepted', 'running'):
                return result
            if time.monotonic() >= deadline:
                raise TimeoutError('VENUS_EXECUTION_WAIT_EXPIRED')
            time.sleep(interval)

    def cancel(self, request):
        if self.runtime.catalog.get(request.method_id).mode != self.expected_mode:
            raise VenusExecutionError('EXECUTION_MODE_REQUIRED')
        return self.runtime.cancel.execute(request)

    def station(self):
        return self.runtime.status.execute(None)

    def set_physical_permission(self, enabled, _proof):
        return self.runtime.status.execute(enabled)

    def logs(self, request, offset=0, limit=65536, stream='receipt'):
        self.inspect(request)
        return self.runtime.read_logs.execute((request.job_id, offset, limit, stream))

    def definitive_rejection(self, error):
        return error.code if isinstance(error, VenusExecutionError) else None


stations = {}
stations_lock = Lock()


def station_for_workspace(workspace, settings):
    with stations_lock:
        station = stations.get(workspace)
        if station is None:
            station = VenusStation(Path(workspace), settings)
            stations[workspace] = station
        else:
            station.configure(settings)
        return station
