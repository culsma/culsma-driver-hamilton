"""Emit the HiG lifecycle for the OS-selected execution mode."""
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext


class HamiltonHiGMethodInteractor:
    drive_range_g = (250, 5000)
    maximum_hold_seconds = 3600
    phases = ('CONNECT', 'QUERY_BEFORE', 'HOME', 'CLOSE_BEFORE', 'OPEN_BUCKET_0',
              'CLOSE_FOR_SPIN', 'SPIN_AND_WAIT', 'QUERY_AFTER', 'CHECK_SPIN_ERROR',
              'DISCONNECT')

    def source(self, gs=250, seconds=2, acceleration=100, deceleration=100, *, transported=False, mode='simulation', adapter_id='0'):
        if (type(gs) not in (int, float) or not self.drive_range_g[0] <= gs <= self.drive_range_g[1]
                or type(seconds) not in (int, float) or not 0 < seconds <= self.maximum_hold_seconds):
            raise ValueError('Simulation requires 250..5000 G and 0..3600 seconds')
        if any(type(v) not in (int, float) or not 1 <= v <= 100 for v in (acceleration, deceleration)):
            raise ValueError('Acceleration and deceleration must be 1..100 percent')
        execution = HamiltonExecutionContext(mode)
        lines = [
            ('// Vendor simulation only. No robot, layout, plate transport or physical connection.' if execution.simulated
             else '// HiG hardware execution; loading is declared separately.'),
            '#include "BioNex HiG\\\\HSLHiGCentrifugeLib.hsl"',
            'namespace _Method {',
            'variable result(0);', 'variable spinning(-2);',
            'variable firmware("");', 'variable spinError("");',
            'variable phase("");', 'variable nativeError(0);',
            'function Check(variable name, variable code) void {',
            '  Trace("[CULSMA_HIG_SIM] phase=", name, " return_code=", code);',
            '  if(code!=0) { Trace("[CULSMA] BODY_ERROR phase=",name); abort; }',
            '}',
            'method main() void {', '  onerror goto FAILED;',
            *(['  if(GetSimulationMode()!=1) {',
               '    Trace("[CULSMA] BODY_ERROR SIMULATION_MODE_REQUIRED"); abort;',
               '  }'] if execution.simulated else ['  ' + execution.guard()]),
            f'  Trace("[CULSMA_HIG_SIM] MODE_GUARD venus_simulation={int(execution.simulated)} hardware_simulation={int(execution.simulated)}");',
            ('// Override only the HSL no-op branch; the DLL connection below stays simulated.' if execution.simulated
             else '// Dispatch to the vendor DLL with the configured hardware connection.'),
            '  result=HSLHiGCentrifugeLib::OverrideSimulation(hslFalse);',
            '  Check("WRAPPER_DISPATCH",result);',
        ]
        calls = {
            # The vendor DLL parses the adapter ID as an integer even in simulation.
            # Zero is a placeholder; the immutable third argument selects simulation.
            'CONNECT': execution.hig_connection(adapter_id).split('::', 1)[1],
            'QUERY_BEFORE': 'IsSpinning(spinning)', 'HOME': 'Home()',
            'CLOSE_BEFORE': 'CloseShield()', 'OPEN_BUCKET_0': 'OpenShield(0)',
            'CLOSE_FOR_SPIN': 'CloseShield()',
            'SPIN_AND_WAIT': f'SpinAndWait({gs},{acceleration},{deceleration},{seconds})',
            'QUERY_AFTER': 'IsSpinning(spinning)', 'CHECK_SPIN_ERROR': 'CheckSpinError(spinError)',
            'DISCONNECT': 'Disconnect()',
        }
        phases = tuple(n for n in self.phases if n not in ('HOME', 'CLOSE_BEFORE', 'OPEN_BUCKET_0')) if transported else self.phases
        for name in phases:
            lines.append(f'  phase="{name}";')
            if name.startswith('QUERY_'):
                lines.append('  spinning=-2;')
            lines.extend([f'  result=HSLHiGCentrifugeLib::{calls[name]};', f'  Check("{name}",result);'])
            if name.startswith('QUERY_'):
                lines.extend([
                    f'  Trace("[CULSMA_HIG_SIM] {name} spinning=",spinning);',
                    '  if(spinning!=0) { Trace("[CULSMA] BODY_ERROR ROTOR_NOT_CONFIRMED_STOPPED"); abort; }',
                ])
        lines.extend([
            '  Trace("[CULSMA] BODY_RETURNED;");', '  return;', 'FAILED: {}',
            '  nativeError=err.GetId();', '  onerror goto 0;',
            '  Trace("[CULSMA] BODY_ERROR phase=",phase," native_error=",nativeError);',
            '  abort;', '}', '}', '',
        ])
        from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
        return make_hsl_artifact('hig_simulation.hsl', lines,
                                 generation_time='2026-10-23 00:00').content
