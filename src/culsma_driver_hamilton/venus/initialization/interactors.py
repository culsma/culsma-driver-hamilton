"""Only a hash-pinned original Initialize is eligible for physical completion."""
import re
from .contract import InitializationContract
from ..simulation.interactors import VenusExecutionInteractor

class VenusInitializationInteractor(VenusExecutionInteractor):
    mode = 'physical'
    schema = 'culsma_venus_initialization_receipt_v1'
    completed_diagnostic = 'VENUS_INITIALIZATION_COMPLETED'

    def verify_method(self, method):
        super().verify_method(method)
        if method.physical_operation != 'initialize':
            raise ValueError('INITIALIZATION_OPERATION_REQUIRED')
        InitializationContract.verify(method)

    def trace_completed(self, text, method_path):
        if not super().trace_completed(text, method_path):
            return False
        if re.search(r'_Simulated|ComTrace_Simulator|Simulation mode.*(?:true|on)|E:[A-Z][0-9]:', text, re.I):
            return False
        lines = text.splitlines()
        markers = (r'USER\s*:\s*Trace.*\[CULSMA\] INITIALIZE_REQUEST;',
                   r':\s*Initialize \(Single Step\) - complete;',
                   r'USER\s*:\s*Trace.*\[CULSMA\] INITIALIZE_RETURNED;')
        positions = []
        for marker in markers:
            hits = [i for i,line in enumerate(lines) if re.search(marker,line)]
            if len(hits) != 1: return False
            positions.append(hits[0])
        if positions != sorted(set(positions)): return False
        body = '\n'.join(lines[positions[0]:positions[-1]+1])
        steps = re.findall(r':\s*([^:;]+?) \(Single Step\) - start;', body)
        return steps == ['Initialize']
