"""Driver boundary for a single reviewed vendor initialization; no material result."""
import base64
from dataclasses import asdict
import json
import re
from hashlib import sha256
from ..venus.initialization.contract import InitializationContract
from ..venus.models import SubmitRequest

class HamiltonInitializationInteractor:
    def __init__(self,client): self.client=client

    def describe(self):
        value=self.client.station()
        return {'mode':'physical','state':value['state'],
            'methods':[m for m in value['methods'] if m.get('mode')=='physical' and m.get('operation')=='initialize'],
            'motion':'Original vendor Initialize and normal cleanup; may move multiple axes',
            'material_registration':False}

    def validate(self,identity):
        description=self.describe()
        if description['state']!='ready': raise ValueError('HAM_INITIALIZATION_AGENT_NOT_READY')
        if not any(m['method_id']==identity.get('method_id') and m['bundle_sha256']==identity.get('bundle_sha256')
                   for m in description['methods']): raise ValueError('HAM_INITIALIZATION_METHOD_MISMATCH')

    def request(self,request_id,identity):
        return SubmitRequest(request_id,request_id,request_id,identity['method_id'],identity['bundle_sha256'])

    def submit(self,request_id,identity):
        return self.result(self.request(request_id,identity),self.client.submit(self.request(request_id,identity)))

    def inspect(self,request_id,identity):
        request=self.request(request_id,identity)
        return self.result(request,self.client.inspect(request))

    def cancel(self,request_id,identity):
        request=self.request(request_id,identity)
        return self.result(request,self.client.cancel(request))

    def result(self,request,value):
        if value['state']=='completed':
            receipt_bytes=bytearray();offset=0
            while True:
                page=self.client.logs(request,offset,65536)
                if page.get('offset')!=offset: raise ValueError('HAM_INITIALIZATION_LOG_IDENTITY')
                chunk=base64.b64decode(page['content'],validate=True)
                if page.get('next_offset')!=offset+len(chunk): raise ValueError('HAM_INITIALIZATION_LOG_CURSOR')
                receipt_bytes.extend(chunk)
                if len(receipt_bytes)>1024*1024: raise ValueError('HAM_INITIALIZATION_RECEIPT_TOO_LARGE')
                if not chunk: break
                offset=page['next_offset']
            receipt=json.loads(receipt_bytes)
            if (any(receipt.get(k)!=v for k,v in asdict(request).items())
                    or receipt.get('schema')!='culsma_venus_initialization_receipt_v1'
                    or receipt.get('mode')!='physical' or receipt.get('physical_execution') is not True
                    or receipt.get('simulation_requested') is not False or receipt.get('start_requests')!=1
                    or receipt.get('outcome')!='completed' or receipt.get('vendor_cleanup_completed') is not True
                    or receipt.get('final_run_state')!=0
                    or not isinstance(receipt.get('trace_sha256'),str)
                    or re.fullmatch(r'[a-f0-9]{64}',receipt['trace_sha256']) is None
                    or value.get('diagnostic')!='VENUS_INITIALIZATION_COMPLETED'):
                raise ValueError('HAM_INITIALIZATION_EVIDENCE_INVALID')
            files=receipt.get('files')
            if not isinstance(files,dict): raise ValueError('HAM_INITIALIZATION_EVIDENCE_INVALID')
            expected={name:sha256(content).hexdigest() for name,content in InitializationContract.files().items()}
            identity={'method_id':request.method_id,'entrypoint':InitializationContract.entrypoint,
                'files':files,'mode':'physical','backend':'venus','operation':'initialize'}
            digest=sha256(json.dumps(identity,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            if (set(files)!={*expected,'initialize_layout.lay'}
                    or any(files[name]!=value for name,value in expected.items())
                    or digest!=request.bundle_sha256):
                raise ValueError('HAM_INITIALIZATION_EVIDENCE_INVALID')
            return {**value,'receipt':receipt,'scope':'initialization_only','material_registration':False}
        return {**value, **self.failure_receipt(request)} if value.get('diagnostic') == 'VENUS_COVER_CLEANUP_FAILED' else value

    def failure_receipt(self, request):
        try:
            log = self.client.logs(request)
            if log.get('encoding') != 'base64' or log.get('offset') != 0 or len(log.get('content', '')) > 131072:
                return {}
            receipt = json.loads(base64.b64decode(log['content'], validate=True))
            if (any(receipt.get(k) != v for k, v in asdict(request).items())
                    or receipt.get('schema') != 'culsma_venus_initialization_receipt_v1'
                    or receipt.get('mode') != 'physical' or receipt.get('physical_execution') is not True
                    or not isinstance(receipt.get('cover_recovery'), dict)):
                return {}
            return {'cover_recovery': receipt['cover_recovery'], 'vendor_cleanup_completed': False,
                    'scope': 'initialization_only', 'material_registration': False}
        except Exception:
            return {}
