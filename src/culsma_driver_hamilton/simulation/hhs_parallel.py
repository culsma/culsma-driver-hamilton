"""Independent decoding and overlapping-clock model for HHS waves."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import json
import re

from .models import DecodedAction, SimulationError
from .hhs_pool import HHSPoolSimulation


class HHSParallelDecode:
    def framework(self, lines):
        """Validate the additional lifecycle scaffold before removing it for the legacy parser."""
        slots, timers, result = set(), set(), []
        for number, line in lines:
            device = re.fullmatch(r'variablehhsDevice(\d+)\(-1\);', line)
            timer = re.fullmatch(r'timerhhsTimer(\d+);', line)
            if device or timer:
                group, item = (slots, int(device[1])) if device else (timers, int(timer[1]))
                if item in group:
                    raise SimulationError('HAM_LOCAL_HHS_WAVE_DECLARATION_INVALID')
                group.add(item)
            else:
                result.append((number, line))
        if not slots and not timers:
            return result, slots
        if slots != timers:
            raise SimulationError('HAM_LOCAL_HHS_WAVE_DECLARATION_INVALID')
        expected = [
            'variablehhsActiveIds[];', 'variablehhsCleanupIndex(0);',
            'functionStopHHSForCleanup(variableid)void{',
            'onerrorgotoHHS_STOP_FAILED;',
            'if(HamiltonHeaterShaker3G::StopShaker(id)!=hslTrue){cleanupOk=hslFalse;}',
            'gotoHHS_STOP_HEAT;',
            'HHS_STOP_FAILED:{}onerrorgoto0;cleanupOk=hslFalse;',
            'HHS_STOP_HEAT:{}onerrorgotoHHS_HEAT_FAILED;',
            'if(HamiltonHeaterShaker3G::StopTempCtrl(id)!=hslTrue){cleanupOk=hslFalse;}',
            'onerrorgoto0;return;',
            'HHS_HEAT_FAILED:{}onerrorgoto0;cleanupOk=hslFalse;return;}',
            'functionCleanupHHS()void{',
            'for(hhsCleanupIndex=0;hhsCleanupIndex<hhsActiveIds.GetSize();hhsCleanupIndex++){',
            'StopHHSForCleanup(hhsActiveIds.GetAt(hhsCleanupIndex));', '}',
            'if(cleanupOk!=hslTrue){Trace("[CULSMA] BODY_ERROR hhs_cleanup_unconfirmed");}', '}']
        # Two declarations and one contiguous helper block, with no arbitrary code skipped.
        values = [v for _, v in result]
        start = values.index(expected[0]) if expected[0] in values else -1
        helper = values.index(expected[2]) if expected[2] in values else -1
        cleanup = 'if(hhsOpen==hslTrue){CleanupHHS();HamiltonHeaterShaker3G::Terminate();}'
        if (start < 0 or helper < 0 or values[start:start+2] != expected[:2]
                or values[helper:helper+len(expected)-2] != expected[2:] or values.count(cleanup) != 1):
            raise SimulationError('HAM_LOCAL_HHS_WAVE_CLEANUP_INVALID')
        result = [(n, 'if(hhsOpen==hslTrue){HamiltonHeaterShaker3G::Terminate();}' if v == cleanup else v)
                  for j, (n, v) in enumerate(result)
                  if not start <= j < start+2 and not helper <= j < helper+len(expected)-2]
        return result, slots

    def decode(self, body, cursor, profile, slots):
        reader = HHSWaveReader(body, cursor)
        begin = reader.match(r'Trace\("\[CULSMA_HHS_WAVE\] BEGIN (\d+)"\);')
        tag = begin[1]
        reader.take('hhsActiveIds.SetSize(0);')
        reader.take('HamiltonHeaterShaker3G::SetSimulation(hslTrue);')
        members, actions = {}, []
        while reader.peek().startswith('HamiltonHeaterShaker3G::SetPeripheryBoxNodeName('):
            node = json.loads(reader.match(r'HamiltonHeaterShaker3G::SetPeripheryBoxNodeName\(("[^"\\]+")\);')[1])
            reader.take('hhsOpen=hslTrue;')
            init = reader.match(r'Check\("HHS_INITIALIZE",HamiltonHeaterShaker3G::InitializeDevices\(ML_STAR,HamiltonHeaterShaker3G::ConnectionType::(Star|Usb|Vantage),(\d+),hhsDevices\)\);')
            connection, count = init[1], int(init[2])
            reader.take(f'if(hhsDevices.GetSize()!={count}){{Cleanup();abort;}}')
            group = []
            while reader.peek().startswith('Trace("[CULSMA_HHS_MEMBER]'):
                mark = reader.match(r'Trace\("\[CULSMA_HHS_MEMBER\] (\d+)",("[^"\\]+"),("[^"\\]+")\);')
                slot, module, plate = int(mark[1]), json.loads(mark[2]), json.loads(mark[3])
                p = HHSPoolSimulation().select(profile, module, plate).hhs
                if (slot not in slots or slot in members or module in {m[0] for m in members.values()}
                        or plate in {m[1] for m in members.values()}
                        or (p.connection_type, p.peripherybox_node) != (connection, node)):
                    raise SimulationError('HAM_LOCAL_HHS_WAVE_IDENTITY_INVALID')
                reader.take(f'hhsDevice{slot}=hhsDevices.GetAt({p.device_index-1});')
                reader.take(f'hhsActiveIds.AddAsLast(hhsDevice{slot});')
                members[slot] = (module, plate, p)
                group.append(p)
                actions.append(reader.event('hhs_connect', slot, members, (('device', str(p.device_index)),)))
            if not group or count != max(p.device_count for p in group):
                raise SimulationError('HAM_LOCAL_HHS_WAVE_CONNECTION_INVALID')
        order = sorted(members)
        if len(order) < 2 or str(order[0]) != tag:
            raise SimulationError('HAM_LOCAL_HHS_WAVE_IDENTITY_INVALID')
        steps = {}
        for i in order:
            step = reader.match(r'Trace\("\[CULSMA_BATCH\] STEP_BEGIN ([^"\\]+)"\);')[1]
            if step in steps.values():
                raise SimulationError('HAM_LOCAL_HHS_WAVE_STEP_INVALID')
            steps[i] = step
            while reader.peek().startswith('Trace("[CULSMA_SIMULATION_CLOCK]'):
                clock = reader.match(r'Trace\("\[CULSMA_SIMULATION_CLOCK\] step=([^"\\]+) requested_seconds=([0-9.]+) wall_clock_seconds=([0-9.]+)"\);')
                if clock[1] != step or not 0 < reader.number(clock[3]) <= reader.number(clock[2]):
                    raise SimulationError('HAM_LOCAL_HHS_WAVE_CLOCK_INVALID')
            actions.append(reader.event('hhs_fixture_enter', i, members))
            for phase, function, kind, suffix, params in (
                ('STOP_SHAKER','StopShaker','hhs_stop_shaker','',()),
                ('STOP_HEAT','StopTempCtrl','hhs_stop_heat','',()),
                ('LOCK','SetPlateLock','hhs_lock',',hslTrue',(('locked','1'),))):
                reader.take(f'Check("{phase}",HamiltonHeaterShaker3G::{function}(hhsDevice{i}{suffix}));')
                actions.append(reader.event(kind, i, members, params))
        heated, shaken = set(), set()
        for i in order:
            if reader.peek().startswith(f'Check("HEAT",HamiltonHeaterShaker3G::StartTempCtrl(hhsDevice{i},'):
                heat = reader.match(fr'Check\("HEAT",HamiltonHeaterShaker3G::StartTempCtrl\(hhsDevice{i},([^,]+),hslFalse\)\);')
                value = reader.number(heat[1])
                if not 25 <= value <= 95:
                    raise SimulationError('HAM_LOCAL_HHS_PARAMETERS_UNSUPPORTED')
                heated.add(i)
                actions.append(reader.event('hhs_start_heat', i, members, (('temperature',str(value)),)))
        for i in order:
            if i in heated:
                reader.take(f'Check("WAIT_TEMPERATURE",HamiltonHeaterShaker3G::WaitForTempCtrl(hhsDevice{i}));')
                actions.append(reader.event('hhs_wait_temperature', i, members))
        segment, duration, final = 0, Decimal(0), False
        while not final:
            seconds_in_segment = set()
            for i in order:
                if segment == 0 and reader.peek().startswith(f'Check("SHAKE",HamiltonHeaterShaker3G::StartShaker(hhsDevice{i},'):
                    rpm = int(reader.match(fr'Check\("SHAKE",HamiltonHeaterShaker3G::StartShaker\(hhsDevice{i},(\d+)\)\);')[1])
                    if not 100 <= rpm <= 2500:
                        raise SimulationError('HAM_LOCAL_HHS_PARAMETERS_UNSUPPORTED')
                    shaken.add(i)
                    actions.append(reader.event('hhs_start_shaker', i, members, (('rpm',str(rpm)),)))
                timer = reader.match(fr'Check\("TIMER",hhsTimer{i}\.SetTimer\(([^)]+)\)\);')
                seconds = reader.number(timer[1])
                if not 0 < seconds <= 3600 or i not in heated | shaken:
                    raise SimulationError('HAM_LOCAL_HHS_TIMER_INVALID')
                seconds_in_segment.add(seconds)
                actions.append(reader.event('hhs_timer_start', i, members, (('seconds',str(seconds)),)))
            if len(seconds_in_segment) != 1:
                raise SimulationError('HAM_LOCAL_HHS_WAVE_DURATION_INVALID')
            duration += next(iter(seconds_in_segment))
            segment += 1
            if duration > 72*3600 or segment > 72:
                raise SimulationError('HAM_LOCAL_HHS_TIMER_INVALID')
            for i in order:
                reader.take(f'Check("WAIT_TIMER",hhsTimer{i}.WaitTimer(hslFalse));')
                actions.append(reader.event('hhs_timer_wait', i, members))
                stopping = reader.peek().startswith('Check("STOP",')
                if i == order[0]:
                    final = stopping
                if stopping != final:
                    raise SimulationError('HAM_LOCAL_HHS_WAVE_STOP_INVALID')
                if final:
                    for active, function, kind in ((shaken,'StopShaker','hhs_stop_shaker'),(heated,'StopTempCtrl','hhs_stop_heat')):
                        if i in active:
                            reader.take(f'Check("STOP",HamiltonHeaterShaker3G::{function}(hhsDevice{i}));')
                            actions.append(reader.event(kind, i, members))
        for i in order:
            reader.take(f'Check("UNLOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsDevice{i},hslFalse));')
            actions.append(reader.event('hhs_lock', i, members, (('locked','0'),)))
            actions.append(reader.event('hhs_fixture_leave', i, members))
            reader.take(f'Trace("[CULSMA_BATCH] STEP_RETURNED {steps[i]}");')
        reader.take('HamiltonHeaterShaker3G::Terminate();hhsOpen=hslFalse;')
        actions.extend(reader.event('hhs_disconnect', i, members) for i in order)
        reader.take('hhsActiveIds.SetSize(0);')
        reader.take(f'Trace("[CULSMA_HHS_WAVE] END {tag}");')
        return actions, reader.cursor-cursor


class HHSWaveReader:
    def __init__(self, body, cursor):
        self.body, self.cursor = body, cursor

    def peek(self):
        return self.body[self.cursor][1] if self.cursor < len(self.body) else ''

    def take(self, expected):
        if self.peek() != expected:
            raise SimulationError('HAM_LOCAL_HHS_WAVE_COMMAND_INVALID', self.peek())
        self.cursor += 1

    def match(self, pattern):
        match = re.fullmatch(pattern, self.peek())
        if match is None:
            raise SimulationError('HAM_LOCAL_HHS_WAVE_COMMAND_INVALID', self.peek())
        self.cursor += 1
        return match

    def number(self, value):
        from .interactors import HamiltonMethodDecodeInteractor
        return HamiltonMethodDecodeInteractor().number(value)

    def event(self, kind, slot, members, params=()):
        module, plate, _ = members[slot]
        functions = {'hhs_connect':'InitializeDevices', 'hhs_disconnect':'Terminate',
                     'hhs_fixture_enter':'DeclaredFixtureLoad', 'hhs_fixture_leave':'DeclaredFixtureUnload',
                     'hhs_stop_shaker':'StopShaker', 'hhs_stop_heat':'StopTempCtrl', 'hhs_lock':'SetPlateLock',
                     'hhs_start_heat':'StartTempCtrl', 'hhs_wait_temperature':'WaitForTempCtrl',
                     'hhs_start_shaker':'StartShaker', 'hhs_timer_start':'SetTimer', 'hhs_timer_wait':'WaitTimer'}
        return DecodedAction(kind, functions[kind], self.body[self.cursor-1][0],
                             parameters=(*params, ('parallel','1')), module_id=module, labware=plate)


class HHSParallelSimulation:
    def apply(self, action, state, profile):
        """Isolate each device state; independent countdowns share one wall clock."""
        from .interactors import HamiltonHHSSimulationInteractor
        from .models import SimulationState
        fields = ('hhs_connected','hhs_module_id','hhs_locked','hhs_shaking_rpm',
                  'hhs_temperature_setpoint','hhs_temperature_acknowledged','hhs_timer_seconds')
        module = action.module_id
        device_state = state.hhs_device_states.get(module, {})
        data = {**{k:getattr(SimulationState, k) for k in fields}, **device_state}
        local = deepcopy(state)
        for key in fields:
            setattr(local, key, data[key])
        # Existing single-device checks use one symbolic dock; remap only this
        # device's location and preserve other occupied docks in the shared state.
        destination = 'module:'+module
        if local.plate_locations.get(action.labware) == destination:
            local.plate_locations[action.labware] = 'module:hhs'
        params = dict(action.parameters)
        params.pop('parallel')
        selected = replace(action, parameters=tuple(params.items()))
        now = Decimal(state.virtual_time_seconds)
        event = HamiltonHHSSimulationInteractor().apply(selected, local, profile)
        if action.kind == 'hhs_timer_start':
            data['deadline'] = str(now+Decimal(params['seconds']))
        elif action.kind == 'hhs_timer_wait':
            local.virtual_time_seconds = str(max(now,Decimal(data.pop('deadline'))))
        if local.plate_locations.get(action.labware) == 'module:hhs':
            local.plate_locations[action.labware] = destination
        # Persist only this device's hardware state plus shared model fields.
        state.hhs_device_states[module] = {**data, **{k:getattr(local,k) for k in fields}}
        state.plate_locations = local.plate_locations
        state.hhs_cycle_count = local.hhs_cycle_count
        state.virtual_time_seconds = local.virtual_time_seconds
        state.revision = local.revision
        event['virtual_time_seconds'] = state.virtual_time_seconds
        event['active_modules'] = sorted(k for k,v in state.hhs_device_states.items()
            if v.get('hhs_shaking_rpm') or v.get('hhs_temperature_setpoint') is not None)
        return event
