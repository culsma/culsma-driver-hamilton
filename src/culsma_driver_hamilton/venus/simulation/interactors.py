"""Shared VENUS lifecycle with explicit, non-interchangeable execution policies."""
from dataclasses import asdict
from hashlib import sha256
import json
from math import isfinite
import ntpath
import re
import time
from threading import RLock

from ..models import VenusExecutionError, ExecutionResult
from .models import VenusHttpError
from ...diagnostics.definitions import HamiltonDiagnosticCode


class VenusExecutionInteractor:
    mode = 'simulation'
    schema = 'culsma_venus_simulation_receipt_v1'
    completed_diagnostic = 'VENUS_SIMULATION_COMPLETED'

    def verify_method(self, method):
        if method.mode != self.mode:
            raise ValueError('EXECUTION_MODE_REQUIRED')

    def __init__(self, api, artifacts, timeout=300, interval=.2, clock=time.monotonic, sleep=time.sleep, *, cleanup_timeout=60):
        if (type(timeout) not in (int, float) or not isfinite(timeout) or timeout <= 0
                or type(interval) not in (int, float) or not isfinite(interval) or interval <= 0):
            raise ValueError('Positive finite simulation wait settings required')
        if (type(cleanup_timeout) not in (int, float) or not isfinite(cleanup_timeout)
                or not 0 < cleanup_timeout <= 300):
            raise ValueError('Cleanup observation timeout must be positive and at most 300 seconds')
        self.cleanup_timeout = cleanup_timeout
        self.api, self.artifacts = api, artifacts
        self.timeout, self.interval, self.clock, self.sleep = timeout, interval, clock, sleep
        self.lifecycle_lock = RLock()
        self.cancelled_jobs = set()

    def cancel(self, request, method):
        """End software ownership once VENUS is idle; this is not a robot stop."""
        with self.lifecycle_lock:
            if self.state(method) != 0:
                raise VenusExecutionError('VENUS_NOT_IDLE')
            self.cancelled_jobs.add(request.job_id)

    def require_not_cancelled(self, request):
        with self.lifecycle_lock:
            if request.job_id in self.cancelled_jobs:
                raise VenusExecutionError('OPERATOR_CANCELLED')

    def accepted(self, value):
        return isinstance(value, dict) and value.get('result') is True

    def analyze(self, method, method_path):
        # VENUS can start its internal executor lazily. Only repeat analysis;
        # load and start remain single-attempt operations.
        deadline = self.clock() + min(self.timeout, 20)
        while True:
            try:
                return self.api.exchange(method.venus_port, 'POST', 'analyze', {'MethodFilePath': method_path})
            except VenusHttpError as error:
                details = error.details
                if (details['status'] != 500 or 'actively refused' not in details['body'].lower()
                        or not re.search(r'\b(?:localhost|127\.0\.0\.1):\d+\b', details['body'], re.I)
                        or self.clock() >= deadline):
                    raise
                self.sleep(min(1, max(0, deadline - self.clock())))
                if self.clock() >= deadline or self.state(method) != 0:
                    raise

    def state(self, method):
        value = self.api.exchange(method.venus_port, 'GET', 'run-state')
        if type(value) is not int or value not in range(12):
            raise ValueError('Unknown vendor run-state shape')
        return value

    def wait_initialized(self, method, deadline, request=None):
        while self.clock() < deadline:
            if request is not None:
                self.require_not_cancelled(request)
            state = self.state(method)
            if state == 1:
                return True
            if state not in (0,):
                return False
            self.sleep(self.interval)
        return False

    def observe_completion(self, request, method, method_path, receipt):
        deadline = self.clock() + self.timeout
        fault_deadline = None
        while self.clock() < min(deadline, fault_deadline if fault_deadline is not None else deadline):
            self.require_not_cancelled(request)
            try:
                state = self.state(method)
                # Capture bounded, method-scoped progress for all operations, including centrifugation.
                observed = self.artifacts.trace(method, method_path)
                if observed is not None:
                    content, text = observed
                    receipt['native_faults'] = self.trace_faults(text, method_path)
                    scoped_lines = self.method_trace(text if state == 0 or text.endswith('\n') else text.rsplit('\n', 1)[0], method_path)
                    from .progress import VenusRunProgress
                    receipt['progress'] = VenusRunProgress.observe(scoped_lines)
                    from .centrifuge import CentrifugeEvidenceInteractor
                    receipt['centrifuge'] = CentrifugeEvidenceInteractor().evaluate(scoped_lines, self.mode)
                    from .pipetting import PipettingEvidenceInteractor
                    monitor = PipettingEvidenceInteractor()
                    try:
                        contract = monitor.contract(method, method_path)
                        receipt['pipetting'] = monitor.evaluate(contract, scoped_lines, self.mode)
                    except (OSError, ValueError):
                        receipt['pipetting'] = {'schema':'hamilton_pipetting_evidence_v1', 'status':'invalid',
                            'volume_measured':False, 'actions':[], 'faults':[]}
                    receipt['final_run_state'] = state
                    receipt['stop_observed'] = state == 0
                    if state == 0:
                        receipt['stopped_steps'] = VenusRunProgress.stopped_steps(scoped_lines)
                    receipt['trace_sha256'] = sha256(content).hexdigest()
                    self.artifacts.save(request, receipt, content)
                    if state != 0:
                        if (receipt['native_faults'] or receipt['centrifuge']['status'] == 'failed' or receipt['pipetting']['status'] in ('failed', 'invalid')
                                or any('[CULSMA] BODY_ERROR' in line for line in self.method_trace(text, method_path))):
                            # Native abort may upload TADM curves before idle. Observe
                            # bounded cleanup without replaying or assuming a stop.
                            if fault_deadline is None:
                                fault_deadline = min(deadline, self.clock() + self.cleanup_timeout)
                        self.sleep(self.interval)
                        continue
                    if self.mode == 'physical' and self.cover_cleanup_failed(text, method_path):
                        receipt['vendor_body_returned'] = True
                        receipt['vendor_cleanup_completed'] = False
                        receipt['final_run_state'] = 0
                        receipt['diagnostic'] = 'VENUS_COVER_CLEANUP_FAILED'
                        from ..recovery.cover import VenusCoverRecoveryInteractor
                        self.require_not_cancelled(request)
                        try:
                            receipt['cover_recovery'] = VenusCoverRecoveryInteractor.recover_once(self, request, method)
                        except Exception as error:
                            receipt['cover_recovery'] = {'outcome': 'unknown', 'diagnostic': type(error).__name__}
                        self.artifacts.save(request, receipt, content)
                        return ExecutionResult('unknown', 'VENUS_COVER_CLEANUP_FAILED')
                    if receipt['pipetting']['status'] in ('failed', 'invalid', 'incomplete'):
                        receipt['diagnostic'] = 'VENUS_PIPETTING_FAILED' if receipt['pipetting']['status'] == 'failed' else 'VENUS_PIPETTING_UNVERIFIED'
                        self.artifacts.save(request, receipt, content)
                        return ExecutionResult('unknown', receipt['diagnostic'])
                    if receipt['centrifuge']['status'] in ('failed', 'pending'):
                        receipt['diagnostic'] = 'VENUS_CENTRIFUGE_UNVERIFIED'
                        self.artifacts.save(request, receipt, content)
                        return ExecutionResult('unknown', receipt['diagnostic'])
                    if self.trace_completed(text, method_path):
                        receipt.update(outcome='completed', vendor_cleanup_completed=True,
                            final_run_state=0, trace_sha256=sha256(content).hexdigest(), files=dict(method.files))
                        self.artifacts.save(request, receipt, content)
                        return ExecutionResult('completed', self.completed_diagnostic)
                    if receipt['native_faults'] or any('[CULSMA] BODY_ERROR' in line or 'Method has been aborted' in line for line in self.method_trace(text, method_path)):
                        receipt['vendor_body_error'] = True
                        receipt['diagnostic'] = 'VENUS_METHOD_ABORTED'
                        self.artifacts.save(request, receipt, content)
                        return ExecutionResult('unknown', 'VENUS_METHOD_ABORTED')
            except (OSError, ValueError) as error:
                # Observation may be repeated; load/start must never be repeated.
                receipt['observation_errors'] = receipt.get('observation_errors', 0) + 1
                if isinstance(error, VenusHttpError):
                    receipt['last_http_error'] = error.details
            self.sleep(self.interval)
        diagnostic = 'VENUS_COMPLETION_UNCONFIRMED'
        if fault_deadline is not None:
            diagnostic = ('VENUS_PIPETTING_STOP_UNCONFIRMED' if receipt.get('pipetting', {}).get('status') in ('failed', 'invalid')
                          else 'VENUS_METHOD_STOP_UNCONFIRMED')
        receipt['diagnostic'] = diagnostic
        self.artifacts.save(request, receipt)
        return ExecutionResult('unknown', diagnostic)

    def method_trace(self, text, method_path):
        lines = text.splitlines()
        starts = [i for i, line in enumerate(lines) if (match := re.search(
            r'SYSTEM\s*:\s*Execute method - start;\s*Method file (.+?)\s*$', line))
            and ntpath.normcase(ntpath.normpath(match[1])) == ntpath.normcase(ntpath.normpath(method_path))]
        if len(starts) != 1:
            return []
        tail = lines[starts[0] + 1:]
        end = next((i for i, line in enumerate(tail) if re.search(r'SYSTEM\s*:\s*Execute method - start;', line)), len(tail))
        return tail[:end]

    def cover_cleanup_failed(self, text, method_path):
        lines = self.method_trace(text, method_path)
        returned = [i for i, line in enumerate(lines) if '[CULSMA] BODY_RETURNED;' in line]
        if len(returned) != 1 or any('[CULSMA] BODY_ERROR' in line for line in lines):
            return False
        if any(re.search(r' - (?:error|failed|aborted|complete with error)\b|E:[A-Z][0-9]:', line, re.I)
               for line in lines[:returned[0]]):
            return False
        cleanup = lines[returned[0] + 1:]
        for i, line in enumerate(cleanup):
            if re.search(r'(?:cover[^\n]*unlock|unlock[^\n]*cover|lock[^\n]*cover)[^\n]*(?:error|failed|Process busy)', line, re.I):
                window = '\n'.join(cleanup[i:i + 3])
                if re.search(r'(?:C0\s*:\s*Process busy|Process busy[^\n]*E:C0:)', window, re.I):
                    return True
        return False

    def trace_faults(self, text, method_path):
        """Extract structured firmware identities only from this method's trace."""
        lines = text.splitlines()
        starts = [n for n,line in enumerate(lines) if (match := re.search(
            r'SYSTEM\s*:\s*Execute method - start;\s*Method file (.+?)\s*$', line))
            and ntpath.normcase(ntpath.normpath(match[1])) == ntpath.normcase(ntpath.normpath(method_path))]
        if len(starts) != 1:
            return []
        result = []
        for line in lines[starts[0]+1:]:
            if re.search(r'SYSTEM\s*:\s*Execute method - start;', line):
                break
            # er is the direct-command info register, NOT the be/bw motor
            # error/warning register. In particular er 10 is command rejection.
            if 'ThermoScientific Cytomat Interface' in line and '_CommandWasSuccessful' in line:
                match = re.search(r"i_strOriginalResponse = 'er ([0-9A-Fa-f]{2})'", line)
                if match and match[1] != '00':
                    item = {'module':'Cytomat info','channel':'er','code':match[1].upper()}
                    if item not in result:
                        result.append(item)
            for match in re.finditer(r'\bE:([A-Z][0-9]):([0-9]{2}/[0-9]{2}):(?:Abort|Cancel|Repeat)\b', line):
                item = {'module':'STAR firmware','channel':match[1],'code':match[2]}
                if item not in result:
                    result.append(item)
        return result

    def trace_completed(self, text, method_path):
        # A unique staged method path associates the trace with this attempt.
        lines = text.splitlines()
        starts = []
        for n, line in enumerate(lines):
            match = re.search(r'SYSTEM\s*:\s*Execute method - start;\s*Method file (.+?)\s*$', line)
            if match and ntpath.normcase(ntpath.normpath(match[1])) == ntpath.normcase(ntpath.normpath(method_path)):
                starts.append(n)
        if len(starts) != 1:
            return False
        lines = lines[starts[0]:]
        if any(re.search(r' - (?:error|failed|aborted|complete with error)\b|Method has been aborted|\[CULSMA\] BODY_ERROR', line, re.I) for line in lines):
            return False
        markers = (r'USER\s*:\s*Trace.*\[CULSMA\] BODY_RETURNED;',
                   r'SYSTEM\s*:\s*Execute method - complete;', r'SYSTEM\s*:\s*End method - complete;')
        cursor = -1
        for marker in markers:
            matches = [n for n, line in enumerate(lines) if re.search(marker, line)]
            if len(matches) != 1 or matches[0] <= cursor:
                return False
            cursor = matches[0]
        return True

    def execute(self, request, method):
        try:
            self.verify_method(method)
        except ValueError:
            return ExecutionResult('rejected', 'EXECUTION_MODE_OR_METHOD_REJECTED')
        try:
            method_path = self.artifacts.prepare(request, method)
        except FileExistsError:
            return ExecutionResult('unknown', 'EXECUTION_DIRECTORY_EXISTS')
        except Exception:
            return ExecutionResult('rejected', 'SIMULATION_SNAPSHOT_FAILED')
        receipt = {'schema': self.schema, **asdict(request), 'mode': self.mode,
                   'files': dict(method.files),
                   'simulation_requested': False, 'start_requests': 0, 'method_path': method_path,
                   'outcome': 'unknown', 'physical_execution': self.mode == 'physical'}
        loaded = False
        try:
            with self.lifecycle_lock:
                self.require_not_cancelled(request)
                if self.state(method) != 0:
                    return ExecutionResult('rejected', 'VENUS_NOT_IDLE')
                try:
                    analysis = self.analyze(method, method_path)
                except VenusHttpError as error:
                    if error.details['endpoint'] != 'analyze' or error.details['status'] != 400:
                        raise
                    receipt['http_error'] = error.details
                    receipt['exception_type'] = type(error).__name__
                    receipt.update(outcome='rejected', phase='analyze')
                    return ExecutionResult('rejected', HamiltonDiagnosticCode.ANALYSIS_REJECTED.value)
                if not self.accepted(analysis):
                    receipt.update(outcome='rejected', phase='analyze')
                    return ExecutionResult('rejected', HamiltonDiagnosticCode.ANALYSIS_REJECTED.value)
                receipt['simulation_requested'] = self.mode == 'simulation'
                loaded = True  # A lost load reply may already have entered the vendor lifecycle.
                value = self.api.exchange(method.venus_port, 'PUT', 'load',
                    {'FilePath': method_path, 'Simulation': self.mode == 'simulation', 'ParentWindowHandle': 0})
            if not self.accepted(value):
                return ExecutionResult('unknown', 'VENUS_LOAD_UNCONFIRMED')
            if not self.wait_initialized(method, self.clock() + self.timeout, request):
                return ExecutionResult('unknown', 'VENUS_INITIALIZATION_UNCONFIRMED')
            receipt['initialized'] = True
            try:
                with self.lifecycle_lock:
                    self.require_not_cancelled(request)
                    receipt['start_requests'] = 1  # Set before sending; never retry after a lost response.
                    value = self.api.exchange(method.venus_port, 'POST', 'start')
                    receipt['start_reply_confirmed'] = self.accepted(value)
            except (OSError, ValueError) as error:
                receipt['start_reply_confirmed'] = False
                if isinstance(error, VenusHttpError):
                    receipt['start_http_error'] = error.details
            return self.observe_completion(request, method, method_path, receipt)
        except Exception as error:
            receipt['exception_type'] = type(error).__name__
            if isinstance(error, VenusHttpError):
                receipt['http_error'] = error.details
            return ExecutionResult('unknown' if loaded else 'rejected', HamiltonDiagnosticCode.EXCHANGE_UNCONFIRMED.value)
        finally:
            if receipt['outcome'] != 'completed':
                self.artifacts.save(request, receipt)


class VenusSimulationInteractor(VenusExecutionInteractor):
    """Simulation policy shares lifecycle without any physical fallback."""


class VenusPhysicalExecutionInteractor(VenusExecutionInteractor):
    """Run registered methods through the same VENUS lifecycle in hardware mode."""
    mode = 'physical'
    schema = 'culsma_venus_physical_receipt_v1'
    completed_diagnostic = 'VENUS_PHYSICAL_COMPLETED'

    def verify_method(self, method):
        super().verify_method(method)
        if method.physical_operation != 'execute':
            raise ValueError('VENUS_METHOD_REQUIRED')

    def trace_completed(self, text, method_path):
        return (super().trace_completed(text, method_path)
                and not re.search(r'_Simulated|ComTrace_Simulator|Simulation mode.*(?:true|on)|E:[A-Z][0-9]:', text, re.I))


class ExecutionRoutingInteractor:
    def __init__(self, artifacts, simulation, initialization, physical):
        self.artifacts = artifacts
        self.simulation = simulation
        self.initialization = initialization
        self.physical = physical

    def runner(self, method):
        if method.mode == 'simulation':
            return self.simulation
        if method.physical_operation == 'initialize':
            return self.initialization
        return self.physical

    def cancel(self, request, method):
        self.runner(method).cancel(request, method)

    def execute(self, request, method):
        return self.runner(method).execute(request, method)

    def logs(self, job_id, offset, limit, stream='receipt'):
        return self.artifacts.logs(job_id, offset, limit, stream=stream)
