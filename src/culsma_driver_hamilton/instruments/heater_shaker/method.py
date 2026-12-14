"""Emit HHS vendor commands for the OS-selected execution mode."""
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
from math import isfinite
from .sequence import HeaterShakerLoad, HeaterShakerPhase as Phase, HeaterShakerSequence
from ..pipetting.actions import hsl_number, hsl_string
from decimal import Decimal
import re

from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact


class HamiltonHHSMethodInteractor:
    connection_limits = {'Star': 2, 'Usb': 8, 'Vantage': 8}

    # A software admission bound, not a claim about vendor maximum exposure time.
    maximum_hold_seconds = 72 * 3600

    def timer_segments(self, seconds):
        if (type(seconds) not in (int, float) or not isfinite(seconds)
                or not 0 < seconds <= self.maximum_hold_seconds):
            raise ValueError('HAM_HHS_PARAMETERS_UNSUPPORTED')
        remaining, segments = Decimal(str(seconds)), []
        while remaining > 0:
            segment = min(remaining, Decimal(3600))
            segments.append(format(segment.normalize(), 'f'))
            remaining -= segment
        return tuple(segments)

    def validate_parameters(self, operation, value, seconds, connection, count, index, node, temperature_celsius=None):
        if (operation not in ('thermal_hold', 'orbital_shake')
                or type(value) not in (int, float) or not isfinite(value)
                or (operation == 'thermal_hold' and not 25 <= value <= 95)
                or (operation == 'orbital_shake' and (type(value) is not int or not 100 <= value <= 2500))
                or type(seconds) not in (int, float) or not isfinite(seconds) or not 0 < seconds <= self.maximum_hold_seconds
                or not isinstance(connection, str) or connection not in self.connection_limits
                or type(count) is not int or not 1 <= count <= self.connection_limits[connection]
                or type(index) is not int or not 1 <= index <= count
                or not isinstance(node, str) or re.fullmatch(r'B[1-4]', node) is None):
            raise ValueError('HAM_HHS_PARAMETERS_UNSUPPORTED')
        if temperature_celsius is not None and (operation != 'orbital_shake'
                or type(temperature_celsius) not in (int, float) or not isfinite(temperature_celsius)
                or not 25 <= temperature_celsius <= 95):
            raise ValueError('HAM_HHS_PARAMETERS_UNSUPPORTED')

    def standalone_calls(self, operation, value, seconds, temperature_celsius):
        if operation not in ('thermal_hold', 'orbital_shake'):
            raise ValueError('HAM_HHS_PARAMETERS_UNSUPPORTED')
        load = HeaterShakerLoad(value if operation == 'thermal_hold' else temperature_celsius,
                                value if operation == 'orbital_shake' else None)
        for action in HeaterShakerSequence.plan((load,), self.timer_segments(seconds)):
            if action.phase not in (Phase.LOAD, Phase.UNLOAD):
                name, _, call = HeaterShakerHsl.command(action, 'selected', 'holdTimer', None)
                yield name, call

    def phases(self, operation, seconds=2, temperature_celsius=None):
        names = (name for name, _ in self.standalone_calls(operation, 0, seconds, temperature_celsius))
        return ('INITIALIZE', *names, 'TERMINATE')

    def source(self, operation, value, seconds, connection='Vantage', count=5, index=5, node='B1', *, temperature_celsius=None, mode='simulation'):
        self.validate_parameters(operation, value, seconds, connection, count, index, node, temperature_celsius)
        execution = HamiltonExecutionContext(mode)
        lines = [
            ('// Simulation-only HHS method. Loading is declared; no plate transport is performed.' if execution.simulated
             else '// HHS hardware method. Loading is declared; no plate transport is performed.'),
            ('// Vendor HHS simulation validates control flow, not physical temperature or speed.' if execution.simulated
             else '// Vendor hardware commands; sample measurements require independent observations.'),
            'global device ML_STAR ("layout_generated.lay", "ML_STAR", hslTrue);',
            'namespace _Method {',
            '#include "HamiltonHeaterShaker3G\\\\HamiltonHeaterShaker3G.hsl"',
            'variable devices[];', 'variable selected(-1);', 'variable result(hslFalse);',
            'variable phase("PREFLIGHT");', 'variable nativeError(0);', 'timer holdTimer;',
            'function Check(variable name, variable returned) void {',
            '  Trace("[CULSMA_HHS_SIM] phase=",name," return_code=",returned);',
            '  if(returned!=hslTrue) { Trace("[CULSMA] BODY_ERROR phase=",name); abort; }',
            '}',
            'method main() void {', '  onerror goto FAILED;',
            '  ' + execution.guard('SIMULATION_MODE_REQUIRED'),
            f'  HamiltonHeaterShaker3G::SetSimulation({execution.hsl_simulation});',
            '  HamiltonHeaterShaker3G::SetTraceLevel(2);',
            f'  HamiltonHeaterShaker3G::SetPeripheryBoxNodeName("{node}");',
            f'  Trace("[CULSMA_HHS_SIM] MODE_GUARD venus_simulation={int(execution.simulated)} hhs_simulation={int(execution.simulated)} operation={operation}");',
            f'  Trace("[CULSMA_HHS_SIM] fidelity={execution.fidelity()} sample_temperature_measured=0");',
            '  phase="INITIALIZE";',
            f'  result=HamiltonHeaterShaker3G::InitializeDevices(ML_STAR,HamiltonHeaterShaker3G::ConnectionType::{connection},{count},devices);',
            '  Check("INITIALIZE",result);',
            f'  if(devices.GetSize()!={count}) {{ Trace("[CULSMA] BODY_ERROR DEVICE_COUNT_MISMATCH"); abort; }}',
            f'  selected=devices.GetAt({index-1});',
        ]
        for name, call in self.standalone_calls(operation, value, seconds, temperature_celsius):
            lines += [f'  phase="{name}";', f'  result={call};', f'  Check("{name}",result);']
        lines += ['  phase="TERMINATE";', '  HamiltonHeaterShaker3G::Terminate();',
                  '  Trace("[CULSMA_HHS_SIM] phase=TERMINATE returned=1");',
                  '  Trace("[CULSMA] BODY_RETURNED;");', '  return;', 'FAILED: {}',
                  '  nativeError=err.GetId();', '  onerror goto 0;',
                  '  Trace("[CULSMA] BODY_ERROR phase=",phase," native_error=",nativeError);',
                  '  abort;', '}', '}']
        return make_hsl_artifact('hhs_generated.hsl', lines, generation_time='2026-10-23 00:00').content


class HeaterShakerHsl:
    """Translate a planned action to standalone and batch VENUS trace labels and one call."""

    @staticmethod
    def command(action, device, timer, clock):
        prefix = 'HamiltonHeaterShaker3G::'
        load = action.load
        match action.phase:
            case Phase.STOP_SHAKER_BEFORE | Phase.STOP_SHAKER:
                label = 'STOP_SHAKER' if action.phase == Phase.STOP_SHAKER_BEFORE else 'STOP'
                return action.phase.name, label, f'{prefix}StopShaker({device})'
            case Phase.STOP_HEAT_BEFORE | Phase.STOP_HEAT:
                label = 'STOP_HEAT' if action.phase == Phase.STOP_HEAT_BEFORE else 'STOP'
                return action.phase.name, label, f'{prefix}StopTempCtrl({device})'
            case Phase.LOCK | Phase.UNLOCK:
                lock = 'hslTrue' if action.phase == Phase.LOCK else 'hslFalse'
                return action.phase.name, action.phase.name, f'{prefix}SetPlateLock({device},{lock})'
            case Phase.START_HEAT:
                value = hsl_number(load.temperature) if clock is not None else load.temperature
                return 'START_HEAT', 'HEAT', f'{prefix}StartTempCtrl({device},{value},hslFalse)'
            case Phase.WAIT_TEMPERATURE:
                return 'WAIT_TEMPERATURE_API', 'WAIT_TEMPERATURE', f'{prefix}WaitForTempCtrl({device})'
            case Phase.START_SHAKER:
                return 'START_SHAKER', 'SHAKE', f'{prefix}StartShaker({device},{load.speed})'
            case Phase.START_HOLD:
                seconds = clock.seconds(action.seconds, load.step_id) if clock is not None else action.seconds
                return 'SET_TIMER', 'TIMER', f'{timer}.SetTimer({seconds})'
            case Phase.WAIT_HOLD:
                return 'WAIT_TIMER', 'WAIT_TIMER', f'{timer}.WaitTimer(hslFalse)'
            case _:
                raise ValueError(action.phase)

    @classmethod
    def render(cls, actions, clock, transport, indices=None):
        lines = []
        for action in actions:
            load = action.load
            step = load.step_id
            if action.phase in (Phase.LOAD, Phase.UNLOAD):
                if indices is not None and action.phase == Phase.LOAD:
                    lines.append(f'Trace({hsl_string("[CULSMA_BATCH] STEP_BEGIN " + step)});')
                if action.route is not None:
                    lines += transport.route(*action.route)
                if indices is not None and action.phase == Phase.UNLOAD:
                    lines.append(f'Trace({hsl_string("[CULSMA_BATCH] STEP_RETURNED " + step)});')
            else:
                device = f'hhsDevice{indices[step]}' if indices is not None else 'hhsSelected'
                timer = f'hhsTimer{indices[step]}' if indices is not None else 'batchTimer'
                _, label, call = cls.command(action, device, timer, clock)
                lines.append(f'Check("{label}",{call});')
        return lines
