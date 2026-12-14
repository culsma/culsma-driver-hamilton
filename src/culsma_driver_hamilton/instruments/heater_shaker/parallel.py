"""Overlap independent HHS loads from one OS material effect.

Robot exchanges stay serial. All loads and temperature readiness precede the
hold phase, so waiting for another plate/temperature cannot consume hold time.
"""
from dataclasses import dataclass

# The published hhs_parallel_interactor compatibility module re-exports both helpers.
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_number, hsl_string
from culsma_driver_hamilton.instruments.heater_shaker.method import HamiltonHHSMethodInteractor, HeaterShakerHsl
from .sequence import HeaterShakerLoad, HeaterShakerSequence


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

    def groups(self, block, modules):
        """Keep single steps in place between the explicitly parallel groups."""
        operations, kinds = zip(*block)
        waves = self.waves(operations, kinds, modules)
        by_start = {wave.indices[0]: wave.indices for wave in waves}
        settings = modules['hhs']
        i = 0
        while i < len(operations):
            indices = by_start.get(i, (i,))
            intents = [operations[j].intent for j in indices]
            yield tuple(HeaterShakerLoad.from_intent(intent, settings) for intent in intents), intents[0].duration_seconds
            i += len(indices)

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
        indices = {operations[i].intent.step_id: i for i in wave.indices}
        members = [HeaterShakerLoad.from_intent(operations[i].intent, module, convert_shaking)
                   for i in wave.indices]
        intervals = HamiltonHHSMethodInteractor().timer_segments(operations[wave.indices[0]].intent.duration_seconds)
        actions = HeaterShakerSequence.plan(members, intervals)
        lines += HeaterShakerHsl.render(actions, clock, transport, indices)
        lines += ['HamiltonHeaterShaker3G::Terminate(); hhsOpen=hslFalse;',
                  'hhsActiveIds.SetSize(0);', f'Trace("[CULSMA_HHS_WAVE] END {tag}");']
        for i in wave.indices:
            step_id = operations[i].intent.step_id
            marker = f'Trace({hsl_string("[CULSMA_BATCH] STEP_BEGIN " + step_id)});'
            offset = lines.index(marker) + 1
            lines[offset:offset] = clock.traces(step_id)
        return lines
