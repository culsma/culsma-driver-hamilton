"""Validate emitted native-result guards before interpreting the liquid calls.

This model does not simulate vendor sensors or fabricate native step returns.
It checks that every monitored call has its channel-bound failure guards; then
ordinary model transitions validate the call's actual liquid/geometry inputs.
"""
from hashlib import sha256
import re
from .models import SimulationError


class HamiltonMonitoringDecode:
    header_sha256 = '82d022c5a924c3775f0981d6caefde32c715d150f572d0081ef6406b728a050c'

    def strip(self, lines):
        start = next((i for i, (_, s) in enumerate(lines) if s == '#include"HSLML_STARLib.hsl"'), None)
        if start is None:
            return lines
        end = next((i+1 for i in range(start, len(lines)) if lines[i][1] == '}}'), None)
        if end is None or sha256('\n'.join(s for _, s in lines[start:end]).encode()).hexdigest() != self.header_sha256:
            raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Native result helper changed')
        # Adaptive aspiration independently needs StepReturn even after stripping
        # the monitoring helper. Keep that include in the model's dependency set.
        source = lines[:start] + [lines[start+1]] + lines[end:]
        result, begins, pending, checked = [], [], [], []
        native_channels = []
        phase = False
        i = 0
        while i < len(source):
            number, line = source[i]
            i += 1
            if line == 'monitoringPhaseError=0;':
                if phase or begins or pending:
                    raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Overlapping result phases')
                phase = True
                continue
            begin = re.fullmatch(r'Trace\("\[CULSMA_PIPETTING\] BEGIN ([0-9a-f]{24})"\);', line)
            if begin:
                if pending or begin[1] in begins:
                    raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Duplicate or late begin')
                begins.append(begin[1])
                continue
            if line.startswith('stepResults=CulsmaPipetting::') and 'Prep_Initialize_002(' not in line:
                if pending or not begins:
                    raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Missing call monitoring')
                mask = re.search(r'"([01]{8})"', line)
                if mask is None or len(begins) != mask[1].count('1'):
                    raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Call channel coverage')
                native_channels = [index+1 for index, v in enumerate(mask[1]) if v == '1']
                pending, begins, checked = begins, [], []
            check = re.fullmatch(r'monitoringError=CulsmaMonitoring::CheckChannel\(ML_STAR,stepResults,"([0-9a-f]{24})",([1-8])\);', line)
            if check:
                if not pending or check[1] != pending.pop(0):
                    raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Result token order')
                checked.append(int(check[2]))
                guards = [v for _, v in source[i:i+2]]
                negative = r'if\(monitoringError<0\)\{(?:Cleanup\(\);)?abort;\}'
                error = (r'if\(monitoringError!=0\)\{monitoringPhaseError=1;\}' if phase else
                         r'if\(monitoringError!=0\)\{Trace\("\[CULSMA\] BODY_ERROR pipetting_monitoring_failed"\);(?:Cleanup\(\);)?abort;\}')
                if len(guards) != 2 or not re.fullmatch(negative, guards[0]) or not re.fullmatch(error, guards[1]):
                    raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Missing failure guard')
                i += 2
                if not pending and checked != native_channels:
                    raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Result channel mismatch')
                continue
            if line.startswith('if(monitoringPhaseError!=0)'):
                guard = r'if\(monitoringPhaseError!=0\)\{Trace\("\[CULSMA\] BODY_ERROR pipetting_monitoring_failed"\);(?:Cleanup\(\);)?abort;\}'
                if not phase or pending or not checked or not re.fullmatch(guard, line):
                    raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Invalid phase failure guard')
                phase = False
                continue
            if line.startswith(('monitoring', 'if(monitoring', 'Trace("[CULSMA_PIPETTING]')):
                raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Unsupported monitoring statement')
            if (pending or phase) and 'STEP_RETURNED ' in line:
                raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Step returned before native result guard')
            result.append((number, line))
        if pending or begins or phase:
            raise SimulationError('HAM_LOCAL_MONITORING_INVALID', 'Incomplete monitoring')
        return result
