"""Report vendor-observed centrifuge phases without inventing speed telemetry."""
import re


class CentrifugeEvidenceInteractor:
    def evaluate(self, lines, mode):
        cycles = []
        for line in lines:
            if not re.search(r'^(?:\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?\s+)?LIBRARY:\s*BioNex HiG\s*:', line):
                continue
            if 'SpinAndWait - start;' in line:
                fields = dict(re.findall(r'(i_float\w+)\s*=\s*([0-9.]+)', line))
                cycles.append({'phase': 'spin_command_started', 'spin_returned': False,
                    'error_checked': False, 'error_message': None,
                    'commanded_g': fields.get('i_floatRotationalGs'),
                    'commanded_seconds': fields.get('i_floatTimeSeconds'),
                    'measured_rpm': None, 'rotation_measured': False})
            elif cycles:
                cycle = cycles[-1]
                if 'SpinAndWait - complete;' in line:
                    cycle.update(phase='spin_command_returned', spin_returned=True)
                elif 'CheckSpinError - complete;' in line and cycle['spin_returned']:
                    match = re.search(r"o_stringSpinMessages\s*=\s*'(.*)'\s*$", line)
                    if match:
                        cycle.update(error_checked=True, error_message=match[1],
                                     phase='vendor_error' if match[1] else 'vendor_cycle_completed')
        status = ('not_applicable' if not cycles else 'failed' if any(c['error_message'] for c in cycles)
                  else 'completed' if all(c['spin_returned'] and c['error_checked'] for c in cycles)
                  else 'pending')
        return {'schema': 'hamilton_centrifuge_evidence_v1', 'source': 'vendor_trace',
                'mode': mode, 'status': status, 'rotation_measured': False, 'cycles': cycles}
