"""Submit generated or registered VENUS methods through the Agent."""
from hashlib import sha256
import base64
import json
import time
from contextlib import contextmanager
from math import isfinite
from culsma_driver_hamilton.device_models import HamiltonOperationOutcome
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.remote_models import HamiltonAgentClientPort, RemoteMethodRequest


class HamiltonAgentTransferInteractor:
    station_schema = 'culsma_hamilton_agent_v1'
    unavailable_message = 'Agent is unavailable, busy or isolated'

    @property
    def supports_native_magnetic(self):
        return self.simulation_backend == 'venus'

    def __init__(self, client: HamiltonAgentClientPort, wait_timeout=30, poll_interval=0.1,
                 simulation_backend='venus', generated_methods=None):
        if (type(wait_timeout) not in (int, float) or not isfinite(wait_timeout) or wait_timeout < 0
                or type(poll_interval) not in (int, float) or not isfinite(poll_interval) or poll_interval <= 0):
            raise MethodPreparationError('HAM_AGENT_WAIT_SETTINGS_INVALID', 'Finite wait timeout and positive poll interval required')
        if simulation_backend not in ('venus','local_model'):
            raise MethodPreparationError('HAM_AGENT_SIMULATION_BACKEND_INVALID','Explicit supported simulation backend required')
        self.client = client
        self.wait_timeout, self.poll_interval = wait_timeout, poll_interval
        self.simulation_backend=simulation_backend
        self.generated_methods = generated_methods
        self.progress_observer = None

    @contextmanager
    def observe_progress(self, observer):
        previous, self.progress_observer = self.progress_observer, observer
        try:
            yield
        finally:
            self.progress_observer = previous

    def publish_progress(self, request, prepared):
        """Progress is optional display telemetry, never an execution receipt."""
        if self.progress_observer is None:
            return
        try:
            receipt = self.read_local_receipt(request)
            if (any(receipt.get(k) != v for k, v in vars(request).items())
                    or receipt.get('schema') != f'culsma_venus_{prepared.mode}_receipt_v1'
                    or receipt.get('mode') != prepared.mode
                    or receipt.get('files') != {a.name: a.sha256 for a in prepared.artifacts}):
                return
            progress = receipt.get('progress')
            if not isinstance(progress, dict):
                return
            from culsma_driver_hamilton.interactors.run_progress_interactor import HamiltonRunProgressInteractor
            described = HamiltonRunProgressInteractor.describe(progress, prepared.report)
            if (receipt.get('native_faults') or receipt.get('pipetting', {}).get('status') in ('failed', 'invalid')
                    or described.get('action_state') in ('error', 'failed')):
                described['state'] = 'attention'
            self.progress_observer(described)
        except Exception:
            # A partially written optional observation must not fail the method.
            return

    def wait_with_progress(self, request, prepared):
        if self.progress_observer is None:
            return self.client.wait(request, timeout=self.wait_timeout, interval=self.poll_interval)
        deadline = time.monotonic() + self.wait_timeout
        while True:
            result = self.client.inspect(request)
            if not self.matches(request, prepared, result):
                return result
            self.publish_progress(request, prepared)
            if result['state'] not in ('accepted', 'running'):
                return result
            if time.monotonic() >= deadline:
                raise TimeoutError('VENUS_EXECUTION_WAIT_EXPIRED')
            time.sleep(max(self.poll_interval, .5))

    def identity(self, prepared):
        files = {artifact.name:artifact.sha256 for artifact in prepared.artifacts}
        identity = {'entrypoint':prepared.report['entrypoint'],'files':files}
        if prepared.mode not in ('simulation', 'physical'):
            raise MethodPreparationError('HAM_AGENT_MODE_INVALID', 'Explicit simulation or physical mode required')
        # Preserve commissioned simulation IDs. Identical HSL may be used by
        # both modes, so native physical registrations need a distinct identity.
        mode_identity = {**identity, 'mode': 'physical'} if prepared.mode == 'physical' else identity
        suffix = sha256(json.dumps(mode_identity,sort_keys=True,separators=(',',':')).encode()).hexdigest()[:24]
        kind = prepared.report.get('operation_kind', 'transfer')
        if kind not in ('transfer', 'centrifuge', 'thermal_hold', 'orbital_shake', 'labware_move', 'execution_batch', 'native_maintenance'):
            raise MethodPreparationError('HAM_AGENT_OPERATION_UNSUPPORTED', 'Unknown operation kind')
        identity['method_id'] = 'os-' + kind + '-' + suffix
        digest = sha256(json.dumps(identity,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        return identity['method_id'], digest

    def check_ready(self):
        station = self.client.station()
        if station.get('schema') != self.station_schema or station.get('state') != 'ready':
            raise MethodPreparationError('HAM_AGENT_NOT_READY', self.unavailable_message)

    def cancel_attempt(self, attempt_id, mode, description):
        """Return stopped ownership separately from the liquid execution outcome."""
        identity = {'entrypoint': description.get('entrypoint'), 'files': description.get('artifact_hashes')}
        if not isinstance(identity['entrypoint'], str) or not isinstance(identity['files'], dict) or not identity['files']:
            raise ValueError('HAM_AGENT_RECOVERY_IDENTITY_MISSING')
        try:
            value = self.client.inspect_operation(attempt_id)
        except Exception as error:
            if self.client.definitive_rejection(error) != 'JOB_NOT_FOUND':
                raise
            from types import SimpleNamespace
            prepared = SimpleNamespace(mode=mode, report={'entrypoint': identity['entrypoint'],
                'operation_kind': description.get('operation_kind', 'transfer')},
                artifacts=tuple(SimpleNamespace(name=name, sha256=digest) for name, digest in identity['files'].items()))
            value = self.client.cancel(self.request(prepared, attempt_id))
        suffix = sha256(json.dumps({**identity, **({'mode': 'physical'} if mode == 'physical' else {})},
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:24]
        method_id = value.get('method_id', '')
        digest = sha256(json.dumps({**identity, 'method_id': method_id}, sort_keys=True,
                                  separators=(',', ':')).encode()).hexdigest()
        attempt_hash = sha256(attempt_id.encode()).hexdigest()
        if (value.get('mode') != mode or value.get('attempt_id') != attempt_id
                or value.get('job_id') != 'job-' + attempt_hash or value.get('run_id') != 'operation-' + attempt_hash
                or not method_id.startswith('os-') or not method_id.endswith('-' + suffix)
                or value.get('bundle_sha256') != digest):
            raise ValueError('HAM_AGENT_RECOVERY_IDENTITY_MISMATCH')
        request = RemoteMethodRequest(**{key: value[key] for key in RemoteMethodRequest.__dataclass_fields__})
        if value['state'] not in ('completed', 'rejected', 'cancelled'):
            value = self.client.cancel(request)
        if (any(value.get(k) != v for k, v in vars(request).items()) or value.get('mode') != mode
                or value.get('state') not in ('completed', 'rejected', 'cancelled')):
            raise ValueError('HAM_AGENT_CANCELLATION_UNCONFIRMED')
        return {'attempt_id': attempt_id, 'mode': mode, 'state': 'stopped',
                'evidence_ref': request.job_id, 'agent_state': value['state'],
                'diagnostic': value.get('diagnostic'), 'method_id': method_id,
                'bundle_sha256': digest}

    def operation_logs(self, attempt_id, mode, description, offset=0, limit=65536, stream='receipt'):
        """Read only the Agent job matching the journal's exact generated method."""
        from types import SimpleNamespace
        if (mode not in ('physical', 'simulation') or not isinstance(attempt_id, str) or not attempt_id
                or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 65536
                or stream not in ('receipt', 'trace')):
            raise ValueError('HAM_AGENT_LOG_REQUEST_INVALID')
        files, entrypoint = description.get('artifact_hashes'), description.get('entrypoint')
        if not isinstance(files, dict) or not files or not isinstance(entrypoint, str):
            raise ValueError('HAM_AGENT_LOG_IDENTITY_MISSING')
        prepared = SimpleNamespace(mode=mode, report={'entrypoint': entrypoint,
            'operation_kind': description.get('operation_kind', 'transfer')},
            artifacts=tuple(SimpleNamespace(name=name, sha256=digest) for name, digest in files.items()))
        request = self.request(prepared, attempt_id)
        value = self.client.inspect_operation(attempt_id)
        if not self.matches(request, prepared, value):
            raise ValueError('HAM_AGENT_LOG_IDENTITY_MISMATCH')
        return self.client.logs(request, offset=offset, limit=limit, stream=stream)

    def matching_binding(self, station):
        proof = self.generated_methods.read_binding() if self.generated_methods else None
        return proof if proof and sha256(proof.encode()).hexdigest() == station.get('local_method_binding') else None

    def physical_permission(self, enabled=None):
        try:
            station = self.client.station()
            proof = self.matching_binding(station)
            if enabled is not None:
                if proof is None:
                    raise MethodPreparationError('HAM_AGENT_LOCAL_HANDOFF_MISMATCH',
                                                 'This Agent does not share the OS handoff directory')
                station = self.client.set_physical_permission(enabled, proof)
            return {'available': proof is not None, 'enabled': station.get('allow_physical_execution'),
                    'agent_state': station.get('state')}
        except MethodPreparationError:
            raise
        except Exception as error:
            code = self.client.definitive_rejection(error) or 'HAM_AGENT_PERMISSION_STATUS_UNAVAILABLE'
            raise MethodPreparationError(code, 'Read the Agent status to confirm the effective setting') from error

    def validate(self, prepared):
        if prepared.report.get('local_model_only'):
            raise MethodPreparationError('HAM_MAGNETIC_LOCAL_BACKEND_REQUIRED','Local magnetic bundles have no vendor validation')
        if self.simulation_backend=='local_model' and prepared.mode!='simulation':
            raise MethodPreparationError('HAM_AGENT_LOCAL_SIMULATION_REQUIRED','Local model cannot execute physical methods')
        method_id, digest = self.identity(prepared)
        station = self.client.station()
        if station.get('schema') != self.station_schema or station.get('state') != 'ready':
            raise MethodPreparationError('HAM_AGENT_NOT_READY', self.unavailable_message)
        if prepared.mode == 'physical' and station.get('allow_physical_execution') is False:
            raise MethodPreparationError('PHYSICAL_EXECUTION_DISABLED', 'Enable physical execution for this station')
        if (self.generated_methods is not None and self.simulation_backend == 'venus'
                and prepared.report['entrypoint'].endswith('.hsl')
                and prepared.mode in station.get('local_generated_method_modes', ())):
            if self.matching_binding(station) is None:
                raise MethodPreparationError('HAM_AGENT_LOCAL_HANDOFF_MISMATCH',
                                             'This Agent does not share the OS handoff directory')
            return True
        if not any(item.get('method_id') == method_id and item.get('bundle_sha256') == digest
                   and item.get('mode') == prepared.mode
                   and (prepared.mode!='simulation' or item.get('backend','venus')==self.simulation_backend)
                   for item in station.get('methods', ())):
            raise MethodPreparationError('HAM_AGENT_METHOD_NOT_REGISTERED','The exact prepared method is not commissioned on this Agent')
        return False

    def request(self, prepared, attempt_id):
        method_id, digest = self.identity(prepared)
        suffix = sha256(attempt_id.encode()).hexdigest()
        # This Agent run identifies one device operation; OS run ownership stays in the OS journal.
        return RemoteMethodRequest('job-'+suffix,'operation-'+suffix,attempt_id,method_id,digest)

    def matches(self, request, prepared, result):
        return (isinstance(result, dict)
                and all(result.get(key) == getattr(request,key)
                        for key in ('job_id','run_id','attempt_id','method_id','bundle_sha256'))
                and result.get('mode') == prepared.mode
                and result.get('state') in ('accepted','running','completed','unknown','rejected','cancelled'))

    def read_local_receipt(self,request):
        content=bytearray();maximum=1024*1024
        while len(content)<=maximum:
            offset=len(content);limit=min(65536,maximum-offset+1)
            log=self.client.logs(request,offset=offset,limit=limit)
            chunk=base64.b64decode(log['content'],validate=True)
            if (log.get('encoding')!='base64' or log.get('offset')!=offset
                    or type(log.get('next_offset')) is not int or log['next_offset']!=offset+len(chunk)
                    or len(chunk)>limit):
                raise ValueError('Invalid local receipt cursor')
            content.extend(chunk)
            if len(content)>maximum:
                raise ValueError('Local receipt exceeds size bound')
            if len(chunk)<limit:
                value=json.loads(content)
                if not isinstance(value,dict): raise ValueError('Invalid local receipt shape')
                return value
        raise ValueError('Local receipt incomplete')

    def local_outcome(self,request,prepared,reply_lost):
        try:
            receipt=self.read_local_receipt(request)
            model=receipt['model_receipt'];files={a.name:a.sha256 for a in prepared.artifacts}
            digest=sha256(json.dumps(tuple(sorted(files.items())),separators=(',',':')).encode()).hexdigest()
            count=receipt.get('consumed_tips')
            if (receipt.get('schema')!='culsma_hamilton_local_agent_receipt_v1'
                    or any(receipt.get(k)!=v for k,v in vars(request).items())
                    or receipt.get('mode')!='simulation' or receipt.get('outcome')!='completed'
                    or receipt.get('source')!='local_model' or receipt.get('vendor_simulation') is not False
                    or receipt.get('physical_execution') is not False or receipt.get('files')!=files
                    or model.get('schema')!='culsma_hamilton_local_receipt_v1'
                    or model.get('source')!='local_model' or model.get('vendor_simulation') is not False
                    or model.get('physical_execution') is not False or model.get('attempt_id')!=request.attempt_id
                    or model.get('files')!=files or model.get('bundle_sha256')!=digest
                    or model.get('entrypoint')!=prepared.report['entrypoint']
                    or model.get('diagnostic')!='HAM_LOCAL_MODEL_COMPLETED'
                    or type(count) is not int or count!=prepared.tip_count
                    or count!=sum(e['kind']=='tip_pickup' and e['status']=='returned' for e in model['action_results'])):
                raise ValueError('Local evidence mismatch')
            return HamiltonOperationOutcome('completed',{'job_id':request.job_id,'agent_state':'completed',
                'diagnostic':'HAM_AGENT_LOCAL_SIMULATION_COMPLETED','source':'local_model','vendor_simulation':False,
                'local_simulation_receipt':receipt,'submission_reply_lost':reply_lost},count)
        except Exception:
            return HamiltonOperationOutcome('unknown',{'job_id':request.job_id,
                'diagnostic':'HAM_AGENT_LOCAL_SIMULATION_EVIDENCE_INVALID'})

    def execute(self, prepared, attempt_id):
        stage_method = self.validate(prepared)
        request = self.request(prepared, attempt_id)
        if stage_method:
            self.generated_methods.publish(request.method_id, prepared.mode,
                                           prepared.report['entrypoint'], prepared.artifacts)
        reply_lost = False
        try:
            result = self.client.submit(request)
        except Exception as error:
            rejection = getattr(self.client, 'definitive_rejection', lambda error: None)(error)
            if rejection is not None:
                return HamiltonOperationOutcome('rejected', {'diagnostic': rejection, 'job_id': request.job_id})
            reply_lost = True
            try:
                # GET only. A missing record or a lost read does not authorize another POST.
                result = self.client.inspect(request)
            except Exception:
                return HamiltonOperationOutcome('unknown',{'diagnostic':'HAM_AGENT_SUBMISSION_UNCERTAIN',
                    'job_id':request.job_id,'exception_type':type(error).__name__})
        if not self.matches(request, prepared, result):
            return HamiltonOperationOutcome('unknown',{'diagnostic':'HAM_AGENT_RECEIPT_IDENTITY_INVALID','job_id':request.job_id})
        if result['state'] in ('accepted', 'running'):
            try:
                observed = self.wait_with_progress(request, prepared)
            except Exception as error:
                return HamiltonOperationOutcome('unknown',{'diagnostic':'HAM_AGENT_OBSERVATION_UNCERTAIN',
                    'job_id':request.job_id,'agent_state':result['state'],
                    'exception_type':type(error).__name__,'submission_reply_lost':reply_lost})
            if not self.matches(request, prepared, observed):
                return HamiltonOperationOutcome('unknown',{'diagnostic':'HAM_AGENT_RECEIPT_IDENTITY_INVALID','job_id':request.job_id})
            result = observed
        if (prepared.mode=='simulation' and self.simulation_backend=='local_model' and result['state']=='completed'
                and result.get('diagnostic')=='LOCAL_MODEL_SIMULATION_COMPLETED'):
            return self.local_outcome(request,prepared,reply_lost)
        simulated = prepared.mode == 'simulation'
        native_mode = 'SIMULATION' if simulated else 'PHYSICAL'
        if (prepared.mode in ('simulation', 'physical') and self.simulation_backend=='venus' and result['state'] == 'completed'
                and result.get('diagnostic') == f'VENUS_{native_mode}_COMPLETED'):
            try:
                log = self.client.logs(request)
                value = base64.b64decode(log['content'], validate=True)
                receipt = json.loads(value)
                if (log.get('encoding') != 'base64' or log.get('offset') != 0
                        or receipt.get('schema') != f'culsma_venus_{prepared.mode}_receipt_v1'
                        or any(receipt.get(key) != getattr(request, key) for key in vars(request))
                        or receipt.get('mode') != prepared.mode or receipt.get('outcome') != 'completed'
                        or receipt.get('simulation_requested') is not simulated or receipt.get('initialized') is not True
                        or receipt.get('physical_execution') is not (not simulated) or receipt.get('start_requests') != 1
                        or (not simulated and receipt.get('native_faults') != [])
                        or receipt.get('vendor_cleanup_completed') is not True or receipt.get('final_run_state') != 0
                        or receipt.get('files') != {a.name: a.sha256 for a in prepared.artifacts}
                        or not isinstance(receipt.get('trace_sha256'), str)
                        or len(receipt['trace_sha256']) != 64
                        or any(c not in '0123456789abcdef' for c in receipt['trace_sha256'])):
                    raise ValueError('VENUS execution evidence mismatch')
                self.validate_pipetting_receipt(prepared, receipt)
                return HamiltonOperationOutcome('completed', {'job_id': request.job_id,
                    'agent_state': 'completed', 'diagnostic': f'HAM_AGENT_{native_mode}_COMPLETED',
                    ('simulation_receipt' if simulated else 'physical_receipt'): receipt,
                    'submission_reply_lost': reply_lost}, prepared.tip_count)
            except Exception:
                return HamiltonOperationOutcome('unknown', {'job_id': request.job_id,
                    'diagnostic': f'HAM_AGENT_{native_mode}_EVIDENCE_INVALID'})
        # Process exit alone is not a confirmed VENUS method completion.
        outcome = 'rejected' if result.get('state') == 'rejected' else 'unknown'
        return HamiltonOperationOutcome(outcome,{'job_id':request.job_id,'agent_state':result.get('state'),
            'diagnostic':'HAM_AGENT_DEVICE_EVIDENCE_REQUIRED','agent_diagnostic':result.get('diagnostic'),'run_id_scope':'driver_operation',
            'submission_reply_lost':reply_lost,
            **(self.read_failure_evidence(request,prepared) if self.simulation_backend=='venus' else {})})

    def read_failure_evidence(self, request, prepared):
        """Read bounded, identity-checked diagnostic evidence; never replay execution."""
        try:
            log = self.client.logs(request)
            if log.get('encoding') != 'base64' or log.get('offset') != 0 or len(log.get('content','')) > 131072:
                return {}
            value = json.loads(base64.b64decode(log['content'], validate=True))
            if (value.get('schema') != f'culsma_venus_{prepared.mode}_receipt_v1'
                    or any(value.get(key) != getattr(request,key) for key in vars(request))
                    or value.get('mode') != prepared.mode
                    or value.get('physical_execution') is not (prepared.mode == 'physical')):
                return {}
            # Analysis precedes simulation/load and does not have a method trace.
            if (value.get('phase') == 'analyze' and value.get('outcome') == 'rejected'
                    and value.get('start_requests') == 0 and value.get('simulation_requested') is False):
                analysis = {'start_requests': 0}
                if value.get('http_error', {}).get('endpoint') == 'analyze':
                    analysis['http_status'] = value['http_error']['status']
                return {'analysis': analysis}
            if value.get('simulation_requested') is not (prepared.mode == 'simulation'):
                return {}
            digest = value.get('trace_sha256')
            faults = value.get('native_faults')
            if (not isinstance(digest,str) or len(digest)!=64 or any(c not in '0123456789abcdef' for c in digest)
                    or not isinstance(faults,list) or len(faults)>64):
                return {}
            from culsma_driver_hamilton.interactors.run_progress_interactor import HamiltonRunProgressInteractor
            restart = HamiltonRunProgressInteractor.proposed_restart(value, prepared.report)
            return {'native_faults':faults,'trace_sha256':digest,
                    **({'restart_candidate': restart} if restart else {}),
                    'stop_observed': value.get('stop_observed') is True and value.get('final_run_state') == 0,
                    'pipetting': value.get('pipetting', {}),
                    'centrifuge': value.get('centrifuge', {}),
                    **({'cover_recovery': value['cover_recovery']} if isinstance(value.get('cover_recovery'), dict) else {})}
        except Exception:
            return {}

    def close(self):
        pass

    def validate_pipetting_receipt(self, prepared, receipt):
        contract = next((a for a in prepared.artifacts if a.name == 'pipetting-monitoring.json'), None)
        if contract is None or not json.loads(contract.content)['enabled']:
            return
        expected = json.loads(contract.content)
        value = receipt.get('pipetting', {})
        from culsma_driver_hamilton.venus.simulation.pipetting import pipetting_success_status
        expected_status = pipetting_success_status(expected, prepared.mode)
        if (value.get('status') != expected_status
                or value.get('policy') != expected['policy'] or value.get('volume_measured') is not False
                or value.get('faults') != [] or value.get('actions') != [dict(row, main_error=0) for row in expected['actions']]):
            raise ValueError('VENUS pipetting evidence missing or mismatched')
