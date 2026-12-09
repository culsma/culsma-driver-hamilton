"""Overlap independent HHS loads from one OS material effect.

Robot exchanges stay serial. All loads and temperature readiness precede the
hold phase, so waiting for another plate/temperature cannot consume hold time.
"""
from dataclasses import dataclass

from culsma_driver_hamilton.instruments.pipetting.actions import hsl_number, hsl_string
from culsma_driver_hamilton.instruments.heater_shaker.method import HamiltonHHSMethodInteractor


@dataclass(frozen=True)
class HHSWave:
    indices: tuple[int, ...]


class HamiltonHHSParallelInteractor:
    def waves(self, operations, kinds, modules):
        """Only OS-declared sibling rounds may overlap; never infer protocol independence."""
        result, active, key, devices, plates = [], [], None, set(), set()
        settings = modules.get('hhs', {}).get('step_settings', {})
        loads = modules.get('hhs', {}).get('step_labware', {})
        for i, (op, kind) in enumerate(zip(operations, kinds, strict=True)):
            intent = op.intent
            parent = getattr(op, 'description', {}).get('parent_effect_id')
            current = (parent, getattr(intent, 'capability', None), getattr(intent, 'duration_seconds', None),
                       getattr(intent, 'rate_rpm', None), getattr(intent, 'temperature_celsius', None),
                       tuple(getattr(intent, 'environment_conditions', ()))) if kind == 'hhs' and parent else None
            s = settings.get(intent.step_id, {})
            device, plate = s.get('module_id'), loads.get(intent.step_id)
            if current is None or current != key or device in devices or plate in plates:
                if len(active) > 1:
                    result.append(HHSWave(tuple(active)))
                active, devices, plates = [], set(), set()
            key = current
            if current is not None and device is not None and plate is not None:
                active.append(i)
                devices.add(device)
                plates.add(plate)
        if len(active) > 1:
            result.append(HHSWave(tuple(active)))
        return tuple(result)

    def declarations(self, waves):
        return [line for wave in waves for i in wave.indices
                for line in (f'variable hhsDevice{i}(-1);', f'timer hhsTimer{i};')]

    def cleanup_declarations(self):
        return ['variable hhsActiveIds[];', 'variable hhsCleanupIndex(0);']

    def cleanup_call(self):
        return 'if(hhsOpen==hslTrue) { CleanupHHS(); HamiltonHeaterShaker3G::Terminate(); }'

    def cleanup_functions(self):
        # Continue stopping the other modules even when one connection fails.
        return ['function StopHHSForCleanup(variable id) void {',
                'onerror goto HHS_STOP_FAILED;',
                'if(HamiltonHeaterShaker3G::StopShaker(id)!=hslTrue) { cleanupOk=hslFalse; }',
                'goto HHS_STOP_HEAT;',
                'HHS_STOP_FAILED: {} onerror goto 0; cleanupOk=hslFalse;',
                'HHS_STOP_HEAT: {} onerror goto HHS_HEAT_FAILED;',
                'if(HamiltonHeaterShaker3G::StopTempCtrl(id)!=hslTrue) { cleanupOk=hslFalse; }',
                'onerror goto 0; return;',
                'HHS_HEAT_FAILED: {} onerror goto 0; cleanupOk=hslFalse; return; }',
                'function CleanupHHS() void {',
                'for(hhsCleanupIndex=0;hhsCleanupIndex<hhsActiveIds.GetSize();hhsCleanupIndex++) {',
                'StopHHSForCleanup(hhsActiveIds.GetAt(hhsCleanupIndex));', '}',
                'if(cleanupOk!=hslTrue) { Trace("[CULSMA] BODY_ERROR hhs_cleanup_unconfirmed"); }', '}']

    def connection_groups(self, wave, operations, settings):
        groups = {}
        for i in wave.indices:
            s = settings[operations[i].intent.step_id]
            groups.setdefault((s['connection_type'], s['peripherybox_node']), []).append(i)
        return tuple(groups.values())

    def temperature(self, intent, convert_shaking):
        return (intent.temperature_celsius if intent.capability == 'thermal_hold'
                else convert_shaking(intent).temperature_celsius)

    def emit(self, wave, operations, module, execution, clock, transport, convert_shaking):
        settings, loads = module['step_settings'], module['step_labware']
        tag = str(wave.indices[0])
        lines = [f'Trace("[CULSMA_HHS_WAVE] BEGIN {tag}");', 'hhsActiveIds.SetSize(0);',
                 f'HamiltonHeaterShaker3G::SetSimulation({execution.hsl_simulation});']
        # Initialize each physical connection once; keep its returned handles.
        for group in self.connection_groups(wave, operations, settings):
            first = settings[operations[group[0]].intent.step_id]
            count = max(settings[operations[i].intent.step_id]['device_count'] for i in group)
            lines += [f'HamiltonHeaterShaker3G::SetPeripheryBoxNodeName({hsl_string(first["peripherybox_node"])});',
                      'hhsOpen=hslTrue;',
                      f'Check("HHS_INITIALIZE",HamiltonHeaterShaker3G::InitializeDevices(ML_STAR,HamiltonHeaterShaker3G::ConnectionType::{first["connection_type"]},{count},hhsDevices));',
                      f'if(hhsDevices.GetSize()!={count}) {{ Cleanup(); abort; }}']
            for i in group:
                intent = operations[i].intent
                s = settings[intent.step_id]
                lines += [f'Trace("[CULSMA_HHS_MEMBER] {i}",{hsl_string(s["module_id"])},{hsl_string(loads[intent.step_id])});',
                          f'hhsDevice{i}=hhsDevices.GetAt({s["device_index"]-1});',
                          f'hhsActiveIds.AddAsLast(hhsDevice{i});']
        for i in wave.indices:
            intent = operations[i].intent
            s = settings[intent.step_id]
            lines += [f'Trace({hsl_string("[CULSMA_BATCH] STEP_BEGIN " + intent.step_id)});']
            if s['loading'] == 'robot_transport_simulation':
                lines += transport.route(loads[intent.step_id], s['transport_endpoint'])
            lines += [f'Check("STOP_SHAKER",HamiltonHeaterShaker3G::StopShaker(hhsDevice{i}));',
                      f'Check("STOP_HEAT",HamiltonHeaterShaker3G::StopTempCtrl(hhsDevice{i}));',
                      f'Check("LOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsDevice{i},hslTrue));']
        temperatures = {i:self.temperature(operations[i].intent, convert_shaking) for i in wave.indices}
        for i, temperature in temperatures.items():
            if temperature is not None:
                lines += [f'Check("HEAT",HamiltonHeaterShaker3G::StartTempCtrl(hhsDevice{i},{hsl_number(temperature)},hslFalse));']
        for i, temperature in temperatures.items():
            if temperature is not None:
                lines += [f'Check("WAIT_TEMPERATURE",HamiltonHeaterShaker3G::WaitForTempCtrl(hhsDevice{i}));']
        segments = HamiltonHHSMethodInteractor().timer_segments(operations[wave.indices[0]].intent.duration_seconds)
        for segment_index, segment in enumerate(segments):
            # Start every device timer before waiting for any. Individual timers
            # are absolute countdowns, not N consecutive sleeps.
            for i in wave.indices:
                intent = operations[i].intent
                if segment_index == 0 and intent.capability == 'orbital_shake':
                    lines += [f'Check("SHAKE",HamiltonHeaterShaker3G::StartShaker(hhsDevice{i},{intent.rate_rpm}));']
                lines += [f'Check("TIMER",hhsTimer{i}.SetTimer({clock.seconds(segment, intent.step_id)}));']
            for i in wave.indices:
                intent = operations[i].intent
                lines += [f'Check("WAIT_TIMER",hhsTimer{i}.WaitTimer(hslFalse));']
                if segment_index == len(segments)-1:
                    if intent.capability == 'orbital_shake':
                        lines += [f'Check("STOP",HamiltonHeaterShaker3G::StopShaker(hhsDevice{i}));']
                    if temperatures[i] is not None:
                        lines += [f'Check("STOP",HamiltonHeaterShaker3G::StopTempCtrl(hhsDevice{i}));']
        # Stop all treatment before the first unload; robot time must not extend
        # the treatment of the remaining plates.
        for i in wave.indices:
            intent = operations[i].intent
            s = settings[intent.step_id]
            lines += [f'Check("UNLOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsDevice{i},hslFalse));']
            if s['loading'] == 'robot_transport_simulation':
                lines += transport.route(s['transport_endpoint'], loads[intent.step_id])
            lines += [f'Trace({hsl_string("[CULSMA_BATCH] STEP_RETURNED " + intent.step_id)});']
        lines += ['HamiltonHeaterShaker3G::Terminate(); hhsOpen=hslFalse;',
                  'hhsActiveIds.SetSize(0);', f'Trace("[CULSMA_HHS_WAVE] END {tag}");']
        for i in wave.indices:
            step_id = operations[i].intent.step_id
            marker = f'Trace({hsl_string("[CULSMA_BATCH] STEP_BEGIN " + step_id)});'
            offset = lines.index(marker) + 1
            lines[offset:offset] = clock.traces(step_id)
        return lines
