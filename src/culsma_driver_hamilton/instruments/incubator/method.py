"""Emit Cytomat vendor commands for the OS-selected execution mode."""
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
from math import isfinite
from decimal import Decimal

from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.instruments.incubator.environment import HamiltonCytomatEnvironmentInteractor


class HamiltonCytomatMethodInteractor:
    maximum_hold_seconds = 72 * 3600

    def timer_segments(self, seconds):
        """Keep a single stored-plate exposure using bounded, sequential timers."""
        if (type(seconds) not in (int, float) or not isfinite(seconds)
                or not 0 < seconds <= self.maximum_hold_seconds):
            raise ValueError('HAM_CYTOMAT_PARAMETERS_UNSUPPORTED')
        remaining = Decimal(str(seconds))
        segments = []
        while remaining > 0:
            segment = min(remaining, Decimal(3600))
            segments.append(format(segment, 'f'))
            remaining -= segment
        return tuple(segments)

    def validate_parameters(self, temperature, seconds, port, stacker, level, environment):
        if (type(temperature) not in (int, float) or not isfinite(temperature) or not 25 <= temperature <= 50
                or type(seconds) not in (int, float) or not isfinite(seconds) or not 0 < seconds <= self.maximum_hold_seconds
                or type(port) is not int or not 1 <= port <= 256
                or type(stacker) is not int or stacker < 1 or type(level) is not int or level < 1
                or not isinstance(environment, dict)
                or set(environment) != {'humidity_percent', 'co2_percent', 'o2_percent'}
                or any(type(v) not in (int, float) or not isfinite(v) or not 0 <= v <= 100
                       for v in environment.values())):
            raise ValueError('HAM_CYTOMAT_PARAMETERS_UNSUPPORTED')

    def phases(self):
        return ('INITIALIZE', 'SET_ENVIRONMENT', 'READ_ENVIRONMENT', 'STORE',
                'SET_TIMER', 'WAIT_TIMER', 'RETRIEVE', 'TERMINATE')

    def source(self, temperature, seconds, port, stacker, level, environment, *, mode='simulation'):
        self.validate_parameters(temperature, seconds, port, stacker, level, environment)
        humidity, co2, o2 = (float(environment[k]) for k in ('humidity_percent', 'co2_percent', 'o2_percent'))
        execution = HamiltonExecutionContext(mode)
        readback = 'fixed_stub' if execution.simulated else 'vendor_readback'
        lines = [
            ('// Simulation only: declared exchange fixture; no robot transport or physical environment claim.' if execution.simulated
             else '// Cytomat hardware method using the declared exchange position.'),
            ('// Vendor environment readback is a fixed simulation value, not a stability measurement.' if execution.simulated
             else '// Vendor environment readback is not an independent sample stability measurement.'),
            '#include "ThermoScientific Cytomat Interface\\\\ThermoScientific Cytomat Interface.hsl"',
            'namespace _Method {',
            'variable moduleId(-1), result(hslFalse), phase("PREFLIGHT"), nativeError(0);',
            'variable tn(0.0),ta(0.0),hn(0.0),ha(0.0),cn(0.0),ca(0.0),o2n(0.0),o2a(0.0);',
            'variable closeAttempted(hslFalse);',
            'timer holdTimer;',
            'function CloseSession() void {',
            '  variable closed(hslFalse);',
            '  onerror goto CLOSE_FAILED;',
            '  if((moduleId>=0)&&(closeAttempted==hslFalse)) {',
            '    closeAttempted=hslTrue;',
            '    closed=ThermoScientific_Cytomat_Interface::Terminate(moduleId);',
            '    Trace("[CULSMA_CYTOMAT_SIM] failure_cleanup return_code=",closed);',
            '  }',
            '  return;', 'CLOSE_FAILED: {}', '  onerror goto 0;',
            '  Trace("[CULSMA_CYTOMAT_SIM] failure_cleanup=unconfirmed");', '  return;', '}',
            'function Check(variable name, variable returned) void {',
            '  Trace("[CULSMA_CYTOMAT_SIM] phase=",name," return_code=",returned);',
            '  if(returned!=hslTrue) { Trace("[CULSMA] BODY_ERROR phase=",name); CloseSession(); abort; }',
            '}',
            'method main() void {', '  onerror goto FAILED;',
            '  ' + execution.guard('SIMULATION_MODE_REQUIRED'),
            f'  Trace("[CULSMA_CYTOMAT_SIM] MODE_GUARD venus_simulation={int(execution.simulated)} cytomat_simulation={int(execution.simulated)}");',
            f'  Trace("[CULSMA_CYTOMAT_SIM] fidelity={execution.fidelity()} environment_readback={readback} temperature_stability_verified=0");',
        ]
        environment_emitter = HamiltonCytomatEnvironmentInteractor()
        if not execution.simulated:
            at = lines.index('method main() void {')
            lines[at:at] = environment_emitter.source_lines()
        environment_call = (f'ThermoScientific_Cytomat_Interface::SetEnvironment(moduleId,{float(temperature)},{humidity},{co2},{o2})'
            if execution.simulated else environment_emitter.call('moduleId', temperature, environment))
        calls = [
            ('INITIALIZE', f'ThermoScientific_Cytomat_Interface::Initialize({port},ThermoScientific_Cytomat_Interface::CytomatType::C5,{execution.hsl_simulation},moduleId)'),
            ('SET_ENVIRONMENT', environment_call),
            ('READ_ENVIRONMENT', 'ThermoScientific_Cytomat_Interface::GetEnvironment(moduleId,tn,ta,hn,ha,cn,ca,o2n,o2a)'),
            ('STORE', f'ThermoScientific_Cytomat_Interface::StorePlateByPosition(moduleId,{stacker},{level},hslTrue)'),
        ]
        for segment in self.timer_segments(seconds):
            calls += [('SET_TIMER', f'holdTimer.SetTimer({segment})'), ('WAIT_TIMER', 'holdTimer.WaitTimer(hslFalse)')]
        calls += [('RETRIEVE', f'ThermoScientific_Cytomat_Interface::GetPlateByPosition(moduleId,{stacker},{level},hslTrue)'),
                  ('TERMINATE', 'ThermoScientific_Cytomat_Interface::Terminate(moduleId)')]
        for name, call in calls:
            lines += [f'  phase="{name}";']
            if name == 'TERMINATE':
                lines += ['  closeAttempted=hslTrue;']
            lines += [f'  result={call};', f'  Check("{name}",result);']
            if name == 'READ_ENVIRONMENT':
                lines += [f'  Trace("[CULSMA_CYTOMAT_SIM] {readback} nominal=",tn," actual=",ta);']
        lines += ['  Trace("[CULSMA] BODY_RETURNED;");', '  return;', 'FAILED: {}',
            '  nativeError=err.GetId();', '  onerror goto 0;',
            '  Trace("[CULSMA] BODY_ERROR phase=",phase," native_error=",nativeError);',
            '  CloseSession();', '  abort;', '}', '}']
        return make_hsl_artifact('cytomat_generated.hsl', lines, generation_time='2026-10-23 00:00').content
