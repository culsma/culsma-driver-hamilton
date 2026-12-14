"""Plugin-owned native diagnostic conversion; no recovery authority or OS imports."""
from .definitions import HamiltonDefinitions, HamiltonDiagnosticCode


class HamiltonFaultMappingInteractor:
    def __init__(self, mode=None, schema_version=1):
        if schema_version not in (1,2):
            raise ValueError('Unsupported fault schema')
        self.mode, self.schema_version = mode, schema_version
        self.catalog = HamiltonDefinitions.load()

    def diagnostic_definitions(self):
        return HamiltonDefinitions.document(self.catalog)

    def with_fault_schema(self, version):
        return type(self)(self.mode, version)

    def fault(self, code, operation_id, state, details=None, context=None):
        entry = self.catalog.get(code, {'code':'DEVICE_ERROR','reason':'culsma.device.unclassified'})
        source = 'simulation' if self.mode == 'simulation' or code.startswith('HAM_LOCAL_') else 'driver'
        value = {'code':entry['code'],'source':source,'execution_state':state,
                 'operation_id':operation_id,'location':None,'native_details':{'code':code, **(details or {})}}
        if self.schema_version == 2:
            value.update(schema='culsma_device_fault_v2', reason=entry['reason'],
                basis='trace_replay' if code.startswith('STAR firmware:') else 'model_state' if code.startswith('HAM_LOCAL_') else 'declared_configuration' if state == 'not_started' else 'device_feedback', context=context or {}, stop_observation={'state':'unknown'})
        return value

    def preparation(self, error, operation_id):
        code = getattr(error,'code',type(error).__name__)
        details = {'exception_type': type(error).__name__}
        documents = getattr(error, 'diagnostics', ())
        if (isinstance(documents, (list, tuple)) and documents and isinstance(documents[0], dict)
                and documents[0].get('code') == code):
            details['diagnostic_facts'] = documents[0].get('facts', {})
            if len(documents) > 1:
                details['causes'] = list(documents[1:])
        return [self.fault(code, operation_id, 'not_started', details)]

    def normalize(self, payload):
        if payload.get('outcome') == 'completed':
            return []
        backend = payload.get('payload',{}).get('backend',{})
        if not isinstance(backend,dict):
            backend = {}
        monitoring = self.pipetting_faults(payload, backend)
        if monitoring:
            return monitoring
        native = backend.get('native_faults', [])
        if isinstance(native,list) and native:
            faults = []
            for item in native[:64]:
                if not isinstance(item,dict):
                    continue
                module, channel, code = (item.get(key) for key in ('module','channel','code'))
                if not all(isinstance(value,str) and 0 < len(value) <= 64 for value in (module,channel,code)):
                    continue
                faults.append(self.fault(f'{module}:{channel}:{code}',payload.get('step_id'),'unknown',
                    {'trace_sha256':backend.get('trace_sha256'),
                     **({'cover_recovery':backend['cover_recovery']} if 'cover_recovery' in backend else {})}, {'module':module,'channel':channel}))
            if faults:
                return faults
        code = backend.get('agent_diagnostic') or backend.get('diagnostic') or 'HAM_DEVICE_ERROR'
        fault = self.fault(code,payload.get('step_id'),
            'not_started' if payload.get('outcome') == 'rejected' else 'unknown',
            {'backend_diagnostic':backend.get('diagnostic'), 'job_id':backend.get('job_id'),
             **({'cover_recovery':backend['cover_recovery']} if 'cover_recovery' in backend else {})})
        if code == HamiltonDiagnosticCode.ANALYSIS_REJECTED and payload.get('outcome') == 'rejected':
            fault['native_details']['diagnostic_phase'] = 'analyze'
            if 'analysis' in backend:
                fault['native_details']['diagnostic_facts'] = backend['analysis']
            if self.schema_version == 2:
                fault['basis'] = 'device_feedback'
        if self.schema_version == 2 and backend.get('source') == 'developer_injection':
            fault['basis'] = 'injected'
        return [fault]

    def pipetting_faults(self, payload, backend):
        pipetting = backend.get('pipetting', {})
        if not isinstance(pipetting, dict) or pipetting.get('status') not in {'failed', 'incomplete', 'invalid'}:
            return []
        rows = pipetting.get('faults') or [pipetting.get('interrupted_action') or {}]
        faults = []
        for row in rows:
            code = {6:'HAM_LIQUID_INSUFFICIENT', 102:'HAM_LIQUID_NOT_DETECTED',
                    4:'HAM_PIPETTE_CLOGGED', 17:'HAM_ASPIRATION_IMPROPER'}.get(row.get('main_error'), 'HAM_PIPETTING_UNVERIFIED')
            context = {key:value for key,value in {'channel':row.get('channel'),
                'planned_location':(str(row['labware']) + ' / ' + str(row['position'])) if 'labware' in row and 'position' in row else None}.items() if value is not None}
            fault = self.fault(code, payload.get('step_id'), 'partial',
                {'main_error':row.get('main_error'), 'action':row.get('action'),
                 'stroke_id':row.get('stroke_id'), 'trace_sha256':backend.get('trace_sha256'),
                 'native_faults':backend.get('native_faults', []), 'volume_measured':False}, context)
            if self.schema_version == 2 and self.mode == 'physical' and backend.get('stop_observed') is True:
                digest = backend.get('trace_sha256')
                if isinstance(digest, str) and len(digest) == 64:
                    fault['stop_observation'] = {'state':'confirmed_stopped', 'scope':'Hamilton VENUS method', 'evidence_ref':digest}
            faults.append(fault)
        return faults
