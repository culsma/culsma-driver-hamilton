"""Decode known generated transfer/module subsets and execute an independent model.

No compiler plans, predicted final state, vendor process or network is consulted.
OEM bodies are hash-pinned dependencies, not interpreted native firmware.
"""
from copy import deepcopy
from dataclasses import asdict, replace
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import zlib

from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import remaining_after_aspiration
from ..device_models import HamiltonOperationOutcome
from ..interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from culsma_driver_hamilton.instruments.pipetting.catalog import SdkPipettingCatalog, library_directory
from ..models import MethodPreparationError
from .models import (CYTOMAT_FIXED_READBACK, DecodedAction, DecodedMethod, SimulationCompatibilityProfile, SimulationHiGProfile, SimulationHHSProfile, SimulationCytomatProfile,
                     SimulationError, SimulationResult, SimulationState, SimulationBundleRequest)
from .repository import HamiltonSimulationRepositoryPort
from .head96 import HEAD96, decode_head96
from .cytomat_exchange import EXCHANGE_LAYOUT_BODIES


class HamiltonMethodDecodeInteractor:
    functions = {'Prep_Initialize_002': 'initialize', 'Channel_TipPickUp_001': 'tip_pickup',
        'Channel_Aspirate_002': 'aspirate', 'Channel_AdaptiveAspirate': 'aspirate', 'Channel_Dispense_002': 'dispense',
        'Channel_TipOrNeedleEject_001': 'tip_eject'}

    def compact(self, line):
        return re.sub(r'"(?:\\.|[^"\\])*"|\s+',
                      lambda m: m[0] if m[0].startswith('"') else '', line)

    def number(self, text):
        if not isinstance(text, str) or len(text) > 64 or not re.fullmatch(r'-?(?:\d+(?:\.\d*)?|\.\d+)', text):
            raise SimulationError('HAM_LOCAL_NUMBER_UNSUPPORTED', str(text))
        value = Decimal(text)
        if not value.is_finite():
            raise SimulationError('HAM_LOCAL_NUMBER_UNSUPPORTED')
        return value

    def arguments(self, text):
        literal = r'"(?:\\.|[^"\\])*"'
        pattern = literal + r'(?:\+' + literal + r')*|-?(?:\d+(?:\.\d*)?|\.\d+)|[A-Za-z_][A-Za-z0-9_]*'
        values, cursor = [], 0
        while cursor < len(text):
            match = re.compile(pattern).match(text, cursor)
            if match is None:
                raise SimulationError('HAM_LOCAL_ARGUMENT_UNSUPPORTED', text[cursor:cursor+40])
            token = match[0]
            if token.startswith('"'):
                values.append(('string', ''.join(json.loads(part[0]) for part in re.finditer(literal, token))))
            elif re.match(r'-?[.0-9]', token):
                values.append(('number', self.number(token)))
            else:
                values.append(('reference', token))
            cursor = match.end()
            if cursor < len(text):
                if text[cursor] != ',' or cursor + 1 == len(text):
                    raise SimulationError('HAM_LOCAL_ARGUMENT_UNSUPPORTED', text[cursor:])
                cursor += 1
        return values

    def artifacts(self, artifacts, max_files=128):
        result = {}
        for artifact in artifacts:
            name = artifact.name
            path = PurePosixPath(name)
            if (not name or path.is_absolute() or '..' in path.parts or str(path) != name
                    or any(c in name for c in ('\\', '\x00', '\r', '\n')) or name in result
                    or not isinstance(artifact.content, bytes)
                    or sha256(artifact.content).hexdigest() != artifact.sha256):
                raise SimulationError('HAM_LOCAL_ARTIFACT_INVALID', name)
            result[name] = artifact.content
        if len(result) > max_files or sum(map(len, result.values())) > 32*1024*1024:
            raise SimulationError('HAM_LOCAL_BUNDLE_TOO_LARGE')
        return result

    def libraries(self, files):
        try:
            directory = library_directory(files)
        except MethodPreparationError as error:
            raise SimulationError('HAM_LOCAL_OEM_UNSUPPORTED') from error
        raw = files[directory + '/provenance.json']
        if sha256(raw).hexdigest() != SdkPipettingCatalog.manifest_digest:
            raise SimulationError('HAM_LOCAL_OEM_UNSUPPORTED')
        entries = json.loads(raw)['files']
        from culsma_driver_hamilton.instruments.pipetting.recovery import HamiltonMonitoringRecovery
        derived = {a.name: a.sha256 for a in HamiltonMonitoringRecovery().libraries(SdkPipettingCatalog().load())}
        signatures, includes = {}, set()
        for entry in entries:
            name = directory + '/' + entry['name']
            if sha256(files.get(name, b'')).hexdigest() not in {entry['sha256'], derived[name]}:
                raise SimulationError('HAM_LOCAL_OEM_CHANGED', name)
            if name.endswith('.hsl'):
                signatures[entry['function']] = tuple(entry['parameters'])
                if entry['function'] in self.functions:
                    includes.add('#include' + json.dumps(name))
        if not set(self.functions) <= set(signatures):
            raise SimulationError('HAM_LOCAL_OEM_UNSUPPORTED')
        return signatures, includes

    def layout(self, content):
        codec = HamiltonNativeArchiveInteractor()
        if not content.startswith(codec.header):
            raise SimulationError('HAM_LOCAL_LAYOUT_UNSUPPORTED', 'Generated STAR-54 layout required')
        codec.validate_checksum(content)
        sections, offset = [], len(codec.header)
        for _ in range(4):
            section, offset = codec.read_section(content, offset)
            sections.append(section)
        if [(s.name,s.version) for s in sections] != [('DECKLAY,ML_STAR',5),('DEVICE,ML_STAR',2),('RESOURCES,default',1),('SYSTEM,default',1)]:
            raise SimulationError('HAM_LOCAL_LAYOUT_UNSUPPORTED', 'Native sections')
        trailer = (bytes.fromhex('02000000') + codec.write_string('HxPars,AuditTrailData')
            + bytes.fromhex('0300010000000129') + codec.write_string('SYSTEM,default')
            + bytes.fromhex('010001000000') + codec.write_string('ML_STAR'))
        footer = re.search(rb'\r\n\* \$\$author=',content)
        if footer is None or content[offset:footer.start()] != trailer:
            raise SimulationError('HAM_LOCAL_LAYOUT_UNSUPPORTED', 'Native trailer')
        section = sections[0]
        if (section.name, section.version) != ('DECKLAY,ML_STAR', 5):
            raise SimulationError('HAM_LOCAL_LAYOUT_UNSUPPORTED')
        fields = dict(section.fields)
        if fields.get('Deck') != 'ML_STAR2.DCK' or fields.get('Instrument') != 'ML_STAR':
            raise SimulationError('HAM_LOCAL_LAYOUT_UNSUPPORTED')
        def count(name):
            return self.count(fields, name)
        if not 0 < count('Labware.Cnt') <= 1000 or not 0 < count('Seq.Cnt') <= 1000:
            raise SimulationError('HAM_LOCAL_LAYOUT_INVALID')
        objects = {fields[f'Labware.{i}.Id'] for i in range(1, count('Labware.Cnt')+1)}
        if (len(objects) != count('Labware.Cnt')
                or any(not obj or '/' in obj for obj in objects)):
            raise SimulationError('HAM_LOCAL_LAYOUT_INVALID', 'Invalid or duplicate object')
        positions, sequences = set(), set()
        for i in range(1, count('Seq.Cnt')+1):
            prefix = f'Seq.{i}.'
            name = fields[prefix+'Name']
            if not name or name in sequences:
                raise SimulationError('HAM_LOCAL_LAYOUT_INVALID', 'Sequence count or name')
            sequences.add(name)
            # Native sequences are named, ordered selections, not one-to-one
            # object declarations. Empty, overlapping and repeated selections
            # do not create additional inventory or imply device actions.
            for n in range(1, count(prefix+'Cnt')+1):
                obj, position = fields[prefix+f'Item.{n}.ObjId'], fields[prefix+f'Item.{n}.PosId']
                if obj not in objects or not position or '/' in obj+position:
                    raise SimulationError('HAM_LOCAL_LAYOUT_INVALID', 'Unresolved native position')
                key = obj+'/'+position
                positions.add(key)
        return frozenset(positions)

    def count(self, fields, key):
        value = int(fields[key])
        if not 0 <= value <= 10000:
            raise SimulationError('HAM_LOCAL_LAYOUT_INVALID', key)
        return value

    def source(self, raw):
        match = re.search(rb'// \$\$author=[^\r\n]*?\$\$checksum=([0-9a-f]{8})\$\$length=([0-9]{3})\$\$$', raw)
        if (match is None or zlib.crc32(raw[:match.start(1)]) != int(match[1], 16)
                or int(match[2]) != len(raw)-match.start()+2
                or b'\n' in raw.replace(b'\r\n', b'')):
            raise SimulationError('HAM_LOCAL_HSL_CHECKSUM_INVALID')
        lines = []
        for n, line in enumerate(raw[:match.start()].decode('ascii').splitlines(), 1):
            if line.strip() and not line.lstrip().startswith('//'):
                lines.append((n, self.compact(line)))
        return lines

    def expand_step_functions(self, lines):
        """Inline only the bounded, ordered batch-step form before full validation.

        Every expanded statement still passes the independent lifecycle/action
        decoder; this is not a general HSL function evaluator.
        """
        marker = 'methodmain()void{onerrorgotoFAILED;'
        starts = [i for i, (_, line) in enumerate(lines)
                  if re.fullmatch(r'functionExecuteStep\d+\(\)void\{', line)]
        if not starts:
            return lines
        first, cursor, functions = starts[0], starts[0], []
        while cursor < len(lines) and lines[cursor][1] != marker:
            if lines[cursor][1] != f'functionExecuteStep{len(functions)}()void{{':
                raise SimulationError('HAM_LOCAL_BATCH_FUNCTIONS_INVALID')
            cursor += 1
            body = []
            while cursor < len(lines) and lines[cursor][1] != '}':
                row = lines[cursor]
                if re.search(r'ExecuteStep\d+\(', row[1]) or row[1] == marker:
                    raise SimulationError('HAM_LOCAL_BATCH_FUNCTIONS_INVALID')
                body.append(row)
                cursor += 1
            if not body or cursor == len(lines):
                raise SimulationError('HAM_LOCAL_BATCH_FUNCTIONS_INVALID')
            functions.append(body)
            cursor += 1
        result, calls = list(lines[:first]), 0
        for row in lines[cursor:]:
            match = re.fullmatch(r'ExecuteStep(\d+)\(\);', row[1])
            if match:
                if match[1] != str(calls) or calls >= len(functions):
                    raise SimulationError('HAM_LOCAL_BATCH_FUNCTIONS_INVALID')
                result.extend(functions[calls])
                calls += 1
            else:
                result.append(row)
        if calls != len(functions):
            raise SimulationError('HAM_LOCAL_BATCH_FUNCTIONS_INVALID')
        return result

    def framework(self, lines, includes, batch, motion=False, hig=False, hhs=False, cytomat=False, cy_exchange=False, processing_only=False):
        """Validate every lifecycle line, not just recognized device calls."""
        parallel_slots = set()
        if batch:
            lines = self.expand_step_functions(lines)
            from .channels import validate_channel_group_markers
            lines = validate_channel_group_markers(lines)
            from .hhs_parallel import HHSParallelDecode
            lines, parallel_slots = HHSParallelDecode().framework(lines)
        marker = 'methodmain()void{onerrorgotoFAILED;' if batch else 'namespace_Method{methodmain()void{'
        indexes = [i for i, (_, line) in enumerate(lines) if line == marker]
        if len(indexes) != 1:
            raise SimulationError('HAM_LOCAL_HSL_UNSUPPORTED', 'Unknown method lifecycle')
        start = indexes[0]
        declarations, static, layout = {}, [], None
        for _, line in lines[:start]:
            match = re.fullmatch(r'(sequence|variable)((?:source|target|tip|waste|volumes|channelPositions|channelVolumes)\d+)(\[\])?;', line)
            if match:
                kind, name, array = match.groups()
                if name in declarations or (kind == 'sequence') == bool(array) or (name.startswith(('volumes','channelVolumes'))) != bool(array):
                    raise SimulationError('HAM_LOCAL_HSL_UNSUPPORTED', 'Invalid declaration')
                declarations[name] = 'array' if array else 'sequence'
                continue
            match = re.fullmatch(r'globaldeviceML_STAR\(("(?:\\.|[^"\\])*"),"ML_STAR",hslTrue\);', line)
            if match:
                if layout is not None:
                    raise SimulationError('HAM_LOCAL_HSL_UNSUPPORTED', 'Duplicate device')
                layout = json.loads(match[1])
                continue
            static.append(line)
        if motion:
            includes = includes | {'#include"BioNex HiG\\\\HSLHiGCentrifugeLib.hsl"', '#include"HSLDevLib.hsl"'}
        elif hig:
            includes = includes | {'#include"BioNex HiG\\\\HSLHiGCentrifugeLib.hsl"'}
        if hhs:
            includes = includes | {'#include"HamiltonHeaterShaker3G\\\\HamiltonHeaterShaker3G.hsl"'}
            index = next((i for i,v in enumerate(static) if v=='#include"HamiltonHeaterShaker3G\\\\HamiltonHeaterShaker3G.hsl"'),-1)
            if index<=0 or static[index-1]!='namespace_Method{':
                raise SimulationError('HAM_LOCAL_HHS_NAMESPACE_UNSUPPORTED')
        if cytomat:
            include = '#include"ThermoScientific Cytomat Interface\\\\ThermoScientific Cytomat Interface.hsl"'
            includes = includes | {include}
            index = next((i for i,v in enumerate(static) if v==include),-1)
            if index<0 or static[index+1:index+2]!=['namespace_Method{']:
                raise SimulationError('HAM_LOCAL_CYTOMAT_NAMESPACE_UNSUPPORTED')
        if cy_exchange:
            includes = includes | {v for v in static if v in ('#include"Cell Assays\\\\ExecutingLayer\\\\VantageController\\\\TransportController.hs_"', '#include"transport_sdk/Exchange.hsl"')}
        include_lines = [line for line in static if line.startswith('#include')]
        if len(include_lines) != len(includes) or set(include_lines) != includes:
            raise SimulationError('HAM_LOCAL_HSL_UNSUPPORTED', 'Unsupported include')
        static = [line for line in static if not line.startswith('#include')]
        expected = ['#defineINCLUDED_FROM_METHOD1', 'namespaceCulsmaPipetting{', '}', 'variablestepResults[];']
        if batch:
            # Common batch lifecycle; optional module scaffolds are checked below.
            expected = ['#defineINCLUDED_FROM_METHOD1', 'variablestepResults[];', 'namespaceCulsmaPipetting{', '}',
                'namespace_Method{',
                'variablenativeError(0),batchHomed(hslFalse),cleanupDone(hslFalse),cleanupOk(hslFalse);',
                'variablehigOpen(hslFalse),hhsOpen(hslFalse),cytoOpen(hslFalse);',
                'variablehigResult(0),spinning(-2),spinError(""),firmware("");',
                'variablehhsDevices[];', 'variablehhsSelected(-1),cytoId(-1),moduleResult(hslFalse);',
                'variabletn(0.0),ta(0.0),hn(0.0),ha(0.0),cn(0.0),ca(0.0),o2n(0.0),o2a(0.0);',
                'timerbatchTimer;', 'functionCleanup()void{',
                'if(cleanupDone==hslTrue){return;}cleanupDone=hslTrue;cleanupOk=hslTrue;onerrorgotoCLEANUP_FAILED;',
                'onerrorgoto0;return;', 'CLEANUP_FAILED:{}onerrorgoto0;cleanupOk=hslFalse;',
                'Trace("[CULSMA] BODY_ERROR batch_cleanup_unconfirmed");return;}',
                'functionCheck(variablephase,variablecode)void{',
                'if(code!=hslTrue){Trace("[CULSMA] BODY_ERROR phase=",phase);Cleanup();abort;}}',
                'functionHiGCheck(variablephase,variablecode)void{',
                'if(code!=0){Trace("[CULSMA] BODY_ERROR phase=",phase);Cleanup();abort;}}']
            if motion:
                expected = self.motion_framework(expected)
            elif hig:
                expected = self.hig_framework(expected)
            if processing_only:
                index = expected.index('namespaceCulsmaPipetting{')
                del expected[index:index+2]
            if hhs:
                cleanup_index = expected.index('onerrorgoto0;return;')
                if parallel_slots and hig:
                    cleanup_index = next(i for i,v in enumerate(expected) if v.startswith('if(higOpen==hslTrue)'))
                expected.insert(cleanup_index, 'if(hhsOpen==hslTrue){HamiltonHeaterShaker3G::Terminate();}')
            if cytomat:
                expected.insert(expected.index('onerrorgoto0;return;'),
                    'if(cytoOpen==hslTrue){moduleResult=ThermoScientific_Cytomat_Interface::Terminate(cytoId);if(moduleResult!=hslTrue){cleanupOk=hslFalse;Trace("[CULSMA] BODY_ERROR cytomat_cleanup_unconfirmed");}}')
                if cy_exchange:
                    expected.insert(expected.index('onerrorgoto0;return;')-1, 'TRANSPORTCONTROLLER::_ExitLibrary();')
            prefix = ['if(GetSimulationMode()!=1){Trace("[CULSMA] BODY_ERROR SIMULATION_REQUIRED");abort;}',
                      'Trace("[CULSMA_BATCH] MODE_GUARD venus_simulation=1 hardware_simulation=1");']
            suffix = ['Cleanup();if(cleanupOk!=hslTrue){abort;}', 'Trace("[CULSMA] BODY_RETURNED;");return;',
                'FAILED:{}nativeError=err.GetId();onerrorgoto0;',
                'Trace("[CULSMA] BODY_ERROR native_error=",nativeError);Cleanup();abort;', '}', '}']
        else:
            expected += ['variableresultIndex(0);']
            prefix = ['onerrorgotoCulsmaFailure;', 'Trace("[CULSMA] BEGIN generated method; device outcome unknown");']
            suffix = ['Trace("[CULSMA] BODY_RETURNED; cleanup and final device outcome unverified");',
                'onerrorgoto0;', 'return;', 'CulsmaFailure:{', 'onerrorgoto0;',
                'Trace("[CULSMA] BODY_ERROR; aborting; physical state unknown");', 'abort;', '}', '}}']
        body = lines[start+1:]
        if (static != expected or layout is None
                or [v for _, v in body[:len(prefix)]] != prefix
                or [v for _, v in body[-len(suffix):]] != suffix):
            raise SimulationError('HAM_LOCAL_HSL_UNSUPPORTED', 'Lifecycle differs from supported subset')
        return layout, declarations, body[len(prefix):-len(suffix)]

    def hig_framework(self, common):
        result = list(common)
        result.insert(result.index('onerrorgoto0;return;'),
            'if(higOpen==hslTrue){higResult=HSLHiGCentrifugeLib::Disconnect();if(higResult!=0){cleanupOk=hslFalse;Trace("[CULSMA] BODY_ERROR hig_cleanup_unconfirmed");}}')
        result += [
            'functionStopped()void{spinning=-2;HiGCheck("IS_SPINNING",HSLHiGCentrifugeLib::IsSpinning(spinning));',
            'if(spinning!=0){Trace("[CULSMA] BODY_ERROR ROTOR_NOT_STOPPED");Cleanup();abort;}}',
            'functionHomeEmpty()void{if(batchHomed==hslFalse){Stopped();',
            'HiGCheck("HOME_EMPTY",HSLHiGCentrifugeLib::Home());batchHomed=hslTrue;}}']
        return result

    def motion_framework(self, common):
        """Known generated success/error scaffold, checked independently of emission."""
        result = self.hig_framework(common)
        start = result.index('namespace_Method{')
        result[start:start] = [
            'sequencel_seqSource;', 'sequencel_seqTarget;', 'sequencedeckPlate;',
            'variablei_blnInverseGrip(hslTrue);',
            'variablel_fltGripWidth(122.0),l_fltOpenWidth(129.0),l_fltGripHeight(6.0);',
            'variablei_intIPGLiftUpHeightCentrifuge(5),i_intIPGRetractDistanceCentrifuge(300);']
        result += [
            'functionSetRoute(stringsource,stringsourcePosition,stringtarget,stringtargetPosition)void{',
            'sequenceemptySequence;l_seqSource=emptySequence;l_seqTarget=emptySequence;',
            'l_seqSource.Add(source,sourcePosition);l_seqTarget.Add(target,targetPosition);',
            'l_seqSource.SetCurrentPosition(1);l_seqSource.SetMax(1);',
            'l_seqTarget.SetCurrentPosition(1);l_seqTarget.SetMax(1);}',
            'functionOffsetDeck(stringlabware,variabledelta)void{objectdeck;objectplate;objectedit;',
            'deck=ML_STAR.GetDeckLayoutObject();plate=deck.Labware(labware);',
            'plate.GetObject2("{39A3639F-97AB-444D-86D3-253122BD2202}",edit);',
            'if(edit.IsNull()){Trace("[CULSMA] BODY_ERROR LAYOUT_UNRESOLVED");Cleanup();abort;}edit.MoveDelta(0,0,delta);}']
        return result

    def native_call(self, command, ordinal):
        return f'stepResults=ML_STAR._{command}("33030301_1000_4000_800000000000{ordinal:04d}");'

    def hhs_prelude(self, body, profile):
        if profile.hhs is None:
            raise SimulationError('HAM_LOCAL_HHS_PROFILE_REQUIRED')
        settings = profile.hhs
        expected = ['HamiltonHeaterShaker3G::SetSimulation(hslTrue);',
            f'HamiltonHeaterShaker3G::SetPeripheryBoxNodeName({json.dumps(settings.peripherybox_node)});',
            f'Check("HHS_INITIALIZE",HamiltonHeaterShaker3G::InitializeDevices(ML_STAR,HamiltonHeaterShaker3G::ConnectionType::{settings.connection_type},{settings.device_count},hhsDevices));hhsOpen=hslTrue;',
            f'if(hhsDevices.GetSize()!={settings.device_count}){{Cleanup();abort;}}hhsSelected=hhsDevices.GetAt({settings.device_index - 1});']
        if [v for _,v in body[:4]] != expected:
            raise SimulationError('HAM_LOCAL_HHS_PRELUDE_UNSUPPORTED')
        return DecodedAction('hhs_connect','InitializeDevices',body[2][0],parameters=(('device', str(settings.device_index)),))

    def hhs_fragment(self, body, cursor, profile):
        values = [v for _, v in body[cursor:]]
        if not values or values[0] != 'Check("STOP_SHAKER",HamiltonHeaterShaker3G::StopShaker(hhsSelected));':
            return None
        if profile.hhs is None or len(values) < 8:
            raise SimulationError('HAM_LOCAL_HHS_PROFILE_REQUIRED')
        if values[:3] != ['Check("STOP_SHAKER",HamiltonHeaterShaker3G::StopShaker(hhsSelected));',
                          'Check("STOP_HEAT",HamiltonHeaterShaker3G::StopTempCtrl(hhsSelected));',
                          'Check("LOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsSelected,hslTrue));']:
            raise SimulationError('HAM_LOCAL_HHS_GUARD_UNSUPPORTED')
        def event(kind, function, index, parameters=()):
            return DecodedAction(kind, function, body[cursor+index][0], parameters=parameters)
        actions = [event('hhs_fixture_enter', 'DeclaredFixtureLoad', 0),
                   event('hhs_stop_shaker', 'StopShaker', 0), event('hhs_stop_heat', 'StopTempCtrl', 1),
                   event('hhs_lock', 'SetPlateLock', 2, (('locked', '1'),))]
        offset = 3
        heat = re.fullmatch(r'Check\("HEAT",HamiltonHeaterShaker3G::StartTempCtrl\(hhsSelected,([^,]+),hslFalse\)\);', values[offset])
        if heat:
            temperature = self.number(heat[1])
            if not 25 <= temperature <= 95:
                raise SimulationError('HAM_LOCAL_HHS_PARAMETER_UNSUPPORTED')
            if values[offset+1] != 'Check("WAIT_TEMPERATURE",HamiltonHeaterShaker3G::WaitForTempCtrl(hhsSelected));':
                raise SimulationError('HAM_LOCAL_HHS_FRAGMENT_UNSUPPORTED')
            actions += [event('hhs_start_heat', 'StartTempCtrl', offset, (('temperature', str(temperature)),)),
                        event('hhs_wait_temperature', 'WaitForTempCtrl', offset+1)]
            offset += 2
        shake = re.fullmatch(r'Check\("SHAKE",HamiltonHeaterShaker3G::StartShaker\(hhsSelected,(\d+)\)\);', values[offset])
        if shake:
            rpm = self.number(shake[1])
            if not 100 <= rpm <= 2500:
                raise SimulationError('HAM_LOCAL_HHS_PARAMETER_UNSUPPORTED')
            actions.append(event('hhs_start_shaker', 'StartShaker', offset, (('rpm', str(rpm)),)))
            offset += 1
        if not heat and not shake:
            raise SimulationError('HAM_LOCAL_HHS_PARAMETER_UNSUPPORTED')
        timer_count, duration = 0, Decimal(0)
        while offset < len(values):
            timer = re.fullmatch(r'Check\("TIMER",batchTimer.SetTimer\(([^)]+)\)\);', values[offset])
            if timer is None:
                break
            seconds = self.number(timer[1])
            duration += seconds
            timer_count += 1
            if (not 0 < seconds <= 3600 or duration > 72*3600 or timer_count > 72
                    or offset+1 >= len(values)
                    or values[offset+1] != 'Check("WAIT_TIMER",batchTimer.WaitTimer(hslFalse));'):
                raise SimulationError('HAM_LOCAL_HHS_TIMER_UNSUPPORTED')
            actions += [event('hhs_timer_start', 'SetTimer', offset, (('seconds', str(seconds)),)),
                        event('hhs_timer_wait', 'WaitTimer', offset+1)]
            offset += 2
        if not timer_count:
            raise SimulationError('HAM_LOCAL_HHS_TIMER_UNSUPPORTED')
        for active, kind, function in ((shake, 'hhs_stop_shaker', 'StopShaker'), (heat, 'hhs_stop_heat', 'StopTempCtrl')):
            if active:
                if offset >= len(values) or values[offset] != f'Check("STOP",HamiltonHeaterShaker3G::{function}(hhsSelected));':
                    raise SimulationError('HAM_LOCAL_HHS_FRAGMENT_UNSUPPORTED')
                actions.append(event(kind, function, offset))
                offset += 1
        if offset >= len(values) or values[offset] != 'Check("UNLOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsSelected,hslFalse));':
            raise SimulationError('HAM_LOCAL_HHS_FRAGMENT_UNSUPPORTED')
        actions += [event('hhs_lock', 'SetPlateLock', offset, (('locked', '0'),)),
                    event('hhs_fixture_leave', 'DeclaredFixtureUnload', offset)]
        return actions, offset+1

    def cytomat_fragment(self, body, cursor, profile):
        remaining=body[cursor:]
        values=[v for _,v in remaining]
        if not values or not values[0].startswith('Check("SET_ENVIRONMENT",ThermoScientific_Cytomat_Interface::'):
            return None
        if profile.cytomat is None or len(values)<6:
            raise SimulationError('HAM_LOCAL_CYTOMAT_PROFILE_REQUIRED')
        environment=re.fullmatch(r'Check\("SET_ENVIRONMENT",ThermoScientific_Cytomat_Interface::SetEnvironment\(cytoId,([^,]+),([^,]+),([^,]+),([^,]+)\)\);',values[0])
        if environment is None or any(not re.fullmatch(r'\d+\.\d+',v) for v in environment.groups()):
            raise SimulationError('HAM_LOCAL_CYTOMAT_FLOAT_REQUIRED')
        quantities=tuple(self.number(v) for v in environment.groups())
        if not 25<=quantities[0]<=50 or any(not 0<=v<=100 for v in quantities[1:]):
            raise SimulationError('HAM_LOCAL_CYTOMAT_ENVIRONMENT_UNSUPPORTED')
        expected_prefix = [values[0],
            'Check("READ_ENVIRONMENT",ThermoScientific_Cytomat_Interface::GetEnvironment(cytoId,tn,ta,hn,ha,cn,ca,o2n,o2a));',
            f'Check("STORE",ThermoScientific_Cytomat_Interface::StorePlateByPosition(cytoId,{profile.cytomat.stacker},{profile.cytomat.level},hslTrue));']
        if values[:3] != expected_prefix:
            raise SimulationError('HAM_LOCAL_CYTOMAT_FRAGMENT_UNSUPPORTED')
        parameters=tuple(zip(('temperature','humidity','co2','o2'),map(str,quantities)))
        actions=[DecodedAction('cytomat_set_environment','SetEnvironment',remaining[0][0],parameters=parameters),
            DecodedAction('cytomat_read_environment','GetEnvironment',remaining[1][0]),
            DecodedAction('cytomat_store','StorePlateByPosition',remaining[2][0],f'{profile.cytomat.stacker}:{profile.cytomat.level}')]
        offset, total = 3, Decimal(0)
        while offset < len(values) and values[offset].startswith('Check("TIMER",'):
            timer=re.fullmatch(r'Check\("TIMER",batchTimer.SetTimer\(([^)]+)\)\);',values[offset])
            if (timer is None or not 0<self.number(timer[1])<=3600 or offset+1 >= len(values)
                    or values[offset+1]!='Check("WAIT_TIMER",batchTimer.WaitTimer(hslFalse));'):
                raise SimulationError('HAM_LOCAL_CYTOMAT_TIMER_UNSUPPORTED')
            total += self.number(timer[1])
            if total > 72*3600 or (offset-3)//2 >= 72:
                raise SimulationError('HAM_LOCAL_CYTOMAT_TIMER_UNSUPPORTED')
            actions += [DecodedAction('cytomat_timer_start','SetTimer',remaining[offset][0],parameters=(('seconds',str(self.number(timer[1]))),)),
                DecodedAction('cytomat_timer_wait','WaitTimer',remaining[offset+1][0])]
            offset += 2
        if (not total or offset>=len(values) or values[offset]!=
                f'Check("RETRIEVE",ThermoScientific_Cytomat_Interface::GetPlateByPosition(cytoId,{profile.cytomat.stacker},{profile.cytomat.level},hslTrue));'):
            raise SimulationError('HAM_LOCAL_CYTOMAT_FRAGMENT_UNSUPPORTED')
        actions.append(DecodedAction('cytomat_retrieve','GetPlateByPosition',remaining[offset][0],f'{profile.cytomat.stacker}:{profile.cytomat.level}'))
        return actions,offset+1

    def motion_layout(self, raw, profile):
        if profile.hig is None or profile.hig.profile_id != 'm5_e4_hig_bucket0_r3':
            raise SimulationError('HAM_LOCAL_MOTION_PROFILE_REQUIRED')
        codec = HamiltonNativeArchiveInteractor()
        section, _ = codec.read_section(raw, len(codec.header))
        fields = dict(section.fields)
        expected = {
            profile.hig.labware: ('0','691.7','152.5','182.7','4','plates','1','1'),
            'culsma_hig_bucket0': ('180','754','873.5','248','','default','-1','-1')}
        found = set()
        keys = ('Angle','TForm.3.X','TForm.3.Y','ZTrans','SiteId','Template','TForm.1.X','TForm.2.Y')
        for i in range(1, self.count(fields,'Labware.Cnt')+1):
            prefix = f'Labware.{i}.'
            name = fields[prefix+'Id']
            if name in expected:
                if (tuple(fields.get(prefix+k) for k in keys) != expected[name]
                        or any(fields.get(prefix+k)!='0' for k in ('TForm.1.Y','TForm.1.Z','TForm.2.X','TForm.2.Z'))
                        or fields.get(prefix+'TForm.3.Z')!='1' or fields.get(prefix+'ZTransValue')!='1'
                        or fields.get(prefix+'File','').replace('\\','/').split('/')[-1] != 'ABg_96_VB_DWP_2200ul.rck'):
                    raise SimulationError('HAM_LOCAL_MOTION_LAYOUT_UNSUPPORTED',name+': '+str(tuple(fields.get(prefix+k) for k in keys)))
                found.add(name)
        if found != set(expected):
            raise SimulationError('HAM_LOCAL_MOTION_LAYOUT_UNSUPPORTED')

    def motion_prelude(self, body, files):
        # The exact native records are an independently pinned compatibility boundary.
        if sha256(files.get('execution_batch_generated.stp',b'')).hexdigest() not in (
                'a7d80f13fdc974d00ae4302bf14d755491d8289347eefe63f056a6a442fbc40e',
                '563fb5030317729e4692fddb4fc5b42d1129076ee071abb06093988245860277'):
            raise SimulationError('HAM_LOCAL_MOTION_RECORDS_UNSUPPORTED')
        expected = [self.native_call('1C0C0CB0_7C87_11D3_AD83_0004ACB1DCB2',1),
            self.native_call('86F668D0_478C_41b6_A78B_8B6B8EAA54A7',2),
            'HiGCheck("WRAPPER_DISPATCH",HSLHiGCentrifugeLib::OverrideSimulation(hslFalse));',
            'HiGCheck("CONNECT",HSLHiGCentrifugeLib::Connect("CulsmaHiGSimulation","0",hslTrue,firmware));higOpen=hslTrue;',
            'Stopped();']
        if [line for _,line in body[:5]] != expected:
            raise SimulationError('HAM_LOCAL_MOTION_PRELUDE_UNSUPPORTED')
        return [DecodedAction('initialize','Initialize',body[0][0]),
                DecodedAction('gripper_park','ParkISwap',body[1][0]),
                DecodedAction('hig_connect','Connect',body[3][0]),
                DecodedAction('hig_stopped','IsSpinning',body[4][0])], body[5:]

    def motion_fragment(self, body, cursor, profile, positions):
        """Decode a whole guarded move or spin fragment; reject altered guard order."""
        remaining = body[cursor:]
        values = [line for _,line in remaining]
        home = bool(values and values[0]=='HomeEmpty();')
        offset = int(home)
        close_move = 'Stopped();HiGCheck("CLOSE_BEFORE_MOVE",HSLHiGCentrifugeLib::CloseShield());'
        close_spin = 'Stopped();HiGCheck("CLOSE_FOR_SPIN",HSLHiGCentrifugeLib::CloseShield());'
        actions = []
        if home:
            actions.append(DecodedAction('hig_home_empty_once','Home',remaining[0][0]))
        if len(values)<=offset or values[offset] not in (close_move,close_spin):
            return None
        n = remaining[offset][0]
        actions += [DecodedAction('hig_stopped','IsSpinning',n),DecodedAction('hig_close','CloseShield',n)]
        if values[offset]==close_spin:
            fixture = profile.hig is not None and profile.hig.profile_id=='declared_simulation_fixture_r1'
            if home and not fixture:
                raise SimulationError('HAM_LOCAL_MOTION_UNSUPPORTED','Standalone loaded fixture not supported')
            match = re.fullmatch(r'HiGCheck\("SPIN_AND_WAIT",HSLHiGCentrifugeLib::SpinAndWait\(([^,]+),([^,]+),([^,]+),([^,]+)\)\);',values[offset+1])
            if not match or values[offset+2] != 'Stopped();HiGCheck("CHECK_SPIN_ERROR",HSLHiGCentrifugeLib::CheckSpinError(spinError));':
                raise SimulationError('HAM_LOCAL_HIG_FRAGMENT_UNSUPPORTED')
            gs,accel,decel,seconds = (self.number(v) for v in match.groups())
            if not 250<=gs<=5000 or not 0<seconds<=3600 or not 1<=accel<=100 or not 1<=decel<=100:
                raise SimulationError('HAM_LOCAL_HIG_PARAMETER_UNSUPPORTED')
            params = tuple(zip(('gs','acceleration','deceleration','seconds'),map(str,(gs,accel,decel,seconds))))
            if fixture:
                if not home:
                    raise SimulationError('HAM_LOCAL_HIG_FRAGMENT_UNSUPPORTED')
                actions.append(DecodedAction('hig_fixture_enter','DeclaredFixtureLoad',n))
            actions += [DecodedAction('spin_start','SpinAndWait',remaining[offset+1][0],parameters=params),
                        DecodedAction('spin_wait','SpinAndWait',remaining[offset+1][0],parameters=params),
                        DecodedAction('hig_stopped','IsSpinning',remaining[offset+2][0]),
                        DecodedAction('hig_check_error','CheckSpinError',remaining[offset+2][0])]
            if fixture:
                actions.append(DecodedAction('hig_fixture_leave','DeclaredFixtureUnload',remaining[offset+2][0]))
            return actions,offset+3
        if profile.hig is None or len(values)<offset+16:
            raise SimulationError('HAM_LOCAL_MOTION_PROFILE_REQUIRED')
        route = re.fullmatch(r'SetRoute\((.*)\);',values[offset+2])
        args = self.arguments(route[1]) if route else []
        if len(args)!=4 or any(k!='string' for k,_ in args):
            raise SimulationError('HAM_LOCAL_MOTION_ROUTE_UNSUPPORTED')
        source,first,target,last = [v for _,v in args]
        plate = profile.hig.labware
        outbound = (source,first,target,last)==(plate,'A1','culsma_hig_bucket0','H12')
        inbound = (source,first,target,last)==('culsma_hig_bucket0','H12',plate,'A1')
        if not (outbound or inbound) or home != outbound or not {source+'/'+first,target+'/'+last}<=positions:
            raise SimulationError('HAM_LOCAL_MOTION_ROUTE_UNSUPPORTED')
        prefix = 'OUT' if outbound else 'RETURN'
        get_id,put_id,park_id = (5,8,11) if outbound else (14,17,20)
        skipped = ('M5_APPROACH_CE_Y','M5_APPROACH_CE_POSITION') if outbound else ('M5_RETURN_CE_Y','M5_RETURN_CE_POSITION')
        skip = lambda name: f'Trace("[CULSMA_BATCH] {name} skipped_native_firmware_in_simulation=1");'
        quote = json.dumps(plate)
        expected = [close_move,'HiGCheck("OPEN_BUCKET_0",HSLHiGCentrifugeLib::OpenShield(0));',values[offset+2],
            f'OffsetDeck({quote},-5);',skip('SLOW_'+prefix+'_P'),skip('SLOW_'+prefix+'_Y'),
            self.native_call('CC819D7A_5DD8_4d13_A921_D74A06460F9E',get_id),skip(skipped[0]),skip(skipped[1]),
            self.native_call('E34155E5_7529_4b6b_AE3E_CDDA40789D55',put_id),
            skip('RESTORE_'+prefix+'_P'),skip('RESTORE_'+prefix+'_Y'),
            self.native_call('86F668D0_478C_41b6_A78B_8B6B8EAA54A7',park_id),f'OffsetDeck({quote},5);',
            'Stopped();HiGCheck("CLOSE_AFTER_MOVE",HSLHiGCentrifugeLib::CloseShield());']
        if values[offset:offset+len(expected)]!=expected:
            raise SimulationError('HAM_LOCAL_MOTION_FRAGMENT_UNSUPPORTED')
        def event(kind,function,index,location='',parameters=()):
            return DecodedAction(kind,function,remaining[offset+index][0],location,parameters=parameters)
        actions += [event('hig_open','OpenShield',1),event('deck_offset','MoveDelta',3,plate,(('delta','-5'),)),
            event('plate_get','IPGGet',6,source,(('plate',plate),)),
            event('plate_put','IPGPut',9,target,(('plate',plate),)),event('gripper_park','ParkISwap',12),
            event('deck_offset','MoveDelta',13,plate,(('delta','5'),)),event('hig_stopped','IsSpinning',14),
            event('hig_close','CloseShield',14)]
        return actions,offset+len(expected)

    def action(self, function, values, signatures, sequences, arrays, positions, profile, line):
        if function not in signatures or (function not in self.functions and function not in HEAD96) or len(values) != len(signatures[function]):
            raise SimulationError('HAM_LOCAL_CALL_UNSUPPORTED', function)
        args = dict(zip(signatures[function], values))
        if args.get('ML_STAR') != ('reference', 'ML_STAR'):
            raise SimulationError('HAM_LOCAL_CALL_UNSUPPORTED', 'Wrong device')
        if function in HEAD96:
            return decode_head96(function, args, sequences, positions, profile, line)
        kind = self.functions[function]
        if kind == 'initialize':
            if args['initializeAlways'] != ('number', Decimal(0)):
                raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', 'initializeAlways')
            return DecodedAction(kind, function, line)
        channel_value = args.get('channelVariable', ('', ''))[1]
        sequence_argument = next((value for name,value in args.items() if name.endswith('Sequence')), None)
        multi_sequence = sequence_argument and isinstance(sequences.get(sequence_argument[1], ('',))[0], (list,tuple))
        if isinstance(channel_value,str) and (channel_value != '0'*(profile.channel_index-1)+'1'+'0'*(8-profile.channel_index) or multi_sequence):
            from .channels import decode_channel_vector
            return decode_channel_vector(self,function,values,signatures,sequences,arrays,positions,profile,line)
        pattern = '0'*(profile.channel_index-1)+'1'+'0'*(8-profile.channel_index)
        if args.get('channelVariable') != ('string', pattern):
            raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', 'Single active channel required')
        from .mixing import HamiltonMixSimulation
        mixing = kind == 'aspirate' and HamiltonMixSimulation().requested({k: v for k, (_, v) in args.items()})
        registered = False
        if kind == 'aspirate' and profile.aspiration_methods:
            source = sequences.get(args['aspirateSequence'][1], ('',))[0]
            registered = any(rule['labware'] == source.split('/')[0] and
                             rule['liquid_class'] == args['liquidClass'][1] for rule in profile.aspiration_methods)
        for name, (data_type, value) in args.items():
            if name == 'livePolicy' and function == 'Channel_AdaptiveAspirate':
                if data_type != 'string':
                    raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', name)
                continue  # profile table and selected result checked against actual inventory
            if registered and name in {'aspirateMode', 'capacitiveLLD', 'pressureLLD', 'liquidFollowing', 'submergeDepth',
                                       'liquidHeight', 'touchOff', 'aspPosAboveTouch'}:
                if data_type != 'number':
                    raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', name)
                continue  # checked against the loadout and actual inventory in apply()
            if mixing and name in {'mixCycles', 'mixVolume', 'mixPosition'} and data_type == 'number':
                continue
            if name in {'ML_STAR', 'channelVariable', 'liquidClass', 'volumeArray'} or name.endswith('Sequence'):
                continue
            expected = Decimal(2) if name == 'channelUse' else Decimal(1) if name == 'dispenseMode' else Decimal(0)
            if name == 'liquidHeight':
                heights = profile.aspiration_heights_mm if kind == 'aspirate' else profile.dispense_heights_mm
                if data_type != 'number' or value not in [Decimal(x) for x in heights]:
                    raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', name)
            elif data_type != 'number' or value != expected:
                raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', name)
        sequence_name = {'tip_pickup':'tipSequence', 'aspirate':'aspirateSequence',
                         'dispense':'dispenseSequence', 'tip_eject':'wasteSequence'}[kind]
        data_type, symbol = args[sequence_name]
        if data_type != 'reference' or symbol not in sequences or sequences[symbol][1] is not True:
            raise SimulationError('HAM_LOCAL_SEQUENCE_INVALID', symbol)
        location = sequences[symbol][0]
        if location not in positions:
            raise SimulationError('HAM_LOCAL_POSITION_UNRESOLVED', location)
        volume = Decimal(0)
        if kind in ('aspirate', 'dispense'):
            if args['liquidClass'][0] != 'string' or args['liquidClass'][1] not in profile.liquid_classes:
                raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', 'liquidClass')
            data_type, symbol = args['volumeArray']
            vector = arrays.get(symbol, [])
            if data_type != 'reference' or len(vector) != 16:
                raise SimulationError('HAM_LOCAL_VOLUME_ARRAY_INVALID')
            volume = vector[profile.channel_index-1]
            if any(value != 0 for i, value in enumerate(vector) if i != profile.channel_index-1):
                raise SimulationError('HAM_LOCAL_VOLUME_ARRAY_INVALID', 'Inactive channels must be zero')
            if mixing:
                HamiltonMixSimulation().validate({k: v for k, (_, v) in args.items()}, volume, profile)
            elif not 0 < volume <= Decimal(profile.max_volume_uL) or volume % Decimal(profile.volume_resolution_uL):
                raise SimulationError('HAM_LOCAL_VOLUME_OUT_OF_RANGE')
        parameters = tuple((name, format(v, 'f') if isinstance(v, Decimal) else str(v))
                           for name, (_, v) in args.items())
        return DecodedAction(kind, function, line, location, str(volume), parameters, channel_index=profile.channel_index)

    def valid_tip_cycles(self, actions):
        """A tip may repeat complete strokes only while mixing its original well."""
        actions = [a for a in actions if not a.kind.startswith('mounted_')]
        channels = {a.channel_index for a in actions if a.channel_index}
        if channels:
            return all(self.valid_tip_cycles([replace(a,channel_index=0) for a in actions
                       if a.channel_index==channel or not a.channel_index]) for channel in channels)
        index = 0
        while index < len(actions):
            if actions[index].kind != 'tip_pickup':
                if actions[index].kind in ('aspirate', 'dispense', 'tip_eject'):
                    return False
                index += 1
                continue
            index += 1
            start = index
            from .mixing import HamiltonMixSimulation
            liquid_actions = []
            while index < len(actions) and actions[index].kind == 'aspirate':
                if HamiltonMixSimulation().requested(dict(actions[index].parameters)):
                    liquid_actions.append(actions[index])
                    index += 1
                elif index + 1 < len(actions) and actions[index + 1].kind == 'dispense':
                    liquid_actions.extend(actions[index:index+2])
                    index += 2
                else:
                    return False
            if index == start and index < len(actions) and actions[index].kind == 'tip_eject' and dict(actions[index].parameters).get('return_to_support') == 'true':
                index += 1
                continue
            if index == start or index >= len(actions) or actions[index].kind != 'tip_eject':
                return False
            if liquid_actions:
                ordinary_first = len(liquid_actions) > 1 and liquid_actions[1].kind == 'dispense'
                well = liquid_actions[1 if ordinary_first else 0].location
                later = liquid_actions[2:] if ordinary_first else liquid_actions
                if any(a.location != well for a in later):
                    return False
            index += 1
        return True

    def decode(self, artifacts, entrypoint, profile):
        try:
            return self.decode_method(artifacts, entrypoint, profile)
        except (KeyError, IndexError, UnicodeError, TypeError, InvalidOperation, json.JSONDecodeError) as error:
            raise SimulationError('HAM_LOCAL_BUNDLE_INVALID', type(error).__name__) from error

    def decode_method(self, artifacts, entrypoint, profile):
        if entrypoint == 'cytomat_exchange_generated.hsl':
            from .cytomat_exchange import HamiltonCytomatExchangeDecodeInteractor
            return HamiltonCytomatExchangeDecodeInteractor().decode(artifacts, entrypoint, profile, self)
        if entrypoint == 'cytomat_tube_local.json':
            from .cytomat_tubes import HamiltonCytomatTubeSimulationInteractor
            return HamiltonCytomatTubeSimulationInteractor().decode(self.artifacts(artifacts), entrypoint, profile)
        if entrypoint == 'hhs_tube_vortex_local.json':
            from .hhs_tube_vortex import decode_hhs_vortex
            return decode_hhs_vortex(self.artifacts(artifacts), entrypoint, profile.hhs_vortex)
        if entrypoint=='magnetic_local_generated.json':
            return HamiltonLocalMagneticDecodeInteractor().decode(artifacts,profile)
        files = self.artifacts(artifacts)
        if entrypoint not in ('transfer_generated.hsl', 'execution_batch_generated.hsl') or entrypoint not in files:
            raise SimulationError('HAM_LOCAL_ENTRYPOINT_UNSUPPORTED')
        batch = entrypoint == 'execution_batch_generated.hsl'
        from .monitoring import HamiltonMonitoringDecode
        source = HamiltonMonitoringDecode().strip(self.source(files[entrypoint]))
        cy_exchange = batch and any(v in ('#include"Cell Assays\\\\ExecutingLayer\\\\VantageController\\\\TransportController.hs_"', '#include"transport_sdk/Exchange.hsl"') for _,v in source)
        motion = batch and 'execution_batch_generated.stp' in files and not cy_exchange
        if any(name.startswith('oem/') for name in files):
            raise SimulationError('HAM_LOCAL_OEM_UNSUPPORTED')
        has_pipetting = 'pipetting_sdk/provenance.json' in files
        processing_only = (batch and not cy_exchange and not motion
                           and not has_pipetting)
        if (cy_exchange or processing_only) and not has_pipetting:
            signatures, includes = {}, set()
        else:
            signatures, includes = self.libraries(files)
            for name in HEAD96:
                include = '#include"pipetting_sdk/' + name + '.hsl"'
                if any(v == include for _,v in source):
                    includes.add(include)
                else:
                    signatures.pop(name, None)
        hig = any(v=='#include"BioNex HiG\\\\HSLHiGCentrifugeLib.hsl"' for _,v in source)
        hhs = any(v=='#include"HamiltonHeaterShaker3G\\\\HamiltonHeaterShaker3G.hsl"' for _,v in source)
        cytomat = any(v=='#include"ThermoScientific Cytomat Interface\\\\ThermoScientific Cytomat Interface.hsl"' for _,v in source)
        if (hig and profile.hig is None) or (hhs and profile.hhs is None) or (cytomat and profile.cytomat is None):
            raise SimulationError('HAM_LOCAL_MODULE_PROFILE_REQUIRED')
        if cy_exchange and (not cytomat or hig or hhs or motion):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_PROFILE_REQUIRED')
        if processing_only and not (hig or hhs or cytomat):
            raise SimulationError('HAM_LOCAL_MODULE_PROFILE_REQUIRED')
        if any('CulsmaPipetting::MountedTraverse(' in v or 'CulsmaPipetting::MountedRetract(' in v for _, v in source):
            from culsma_driver_hamilton.instruments.pipetting.catalog import TRAVERSE_HEADERS
            includes |= {'#include' + json.dumps(name) for name in (*TRAVERSE_HEADERS, 'pipetting_sdk/MountedTraverse.hsl')}
        if any(v == '#include"pipetting_sdk/Channel_AdaptiveAspirate.hsl"' for _, v in source):
            includes |= {'#include' + json.dumps(name) for name in
                         ('HSLDevLib.hsl', 'HSLSeqLib.hsl', 'HSLStrLib.hsl', 'HSLErrLib.hsl')}
            # Monitoring headers are validated and stripped before this decoder.
            if any(v == '#include"HSLMlStarStepReturnLib.hsl"' for _, v in source):
                includes.add('#include"HSLMlStarStepReturnLib.hsl"')
        layout, declarations, body = self.framework(source, includes, batch, motion, hig, hhs, cytomat, cy_exchange, processing_only)
        if layout not in files or not layout.endswith('.lay'):
            raise SimulationError('HAM_LOCAL_LAYOUT_MISSING')
        positions = self.layout(files[layout])
        from .channels import native_channel_coordinates
        profile = replace(profile,channel_coordinates=native_channel_coordinates(files[layout]))
        sequences, arrays, actions = {}, {}, []
        if cy_exchange:
            from .cytomat_exchange import HamiltonCytomatExchangeDecodeInteractor
            exchange = HamiltonCytomatExchangeDecodeInteractor()
            actions, body = exchange.batch_prelude(body, files, profile)
        elif motion:
            self.motion_layout(files[layout],profile)
            actions,body = self.motion_prelude(body,files)
        elif hig:
            expected = ['HiGCheck("WRAPPER_DISPATCH",HSLHiGCentrifugeLib::OverrideSimulation(hslFalse));',
                'HiGCheck("CONNECT",HSLHiGCentrifugeLib::Connect("CulsmaHiGSimulation","0",hslTrue,firmware));higOpen=hslTrue;',
                'Stopped();']
            offset = 0 if processing_only else 1
            if (profile.hig.profile_id!='declared_simulation_fixture_r1' or len(body)<offset+3
                    or [v for _,v in body[offset:offset+3]]!=expected):
                raise SimulationError('HAM_LOCAL_HIG_PRELUDE_UNSUPPORTED')
            if not processing_only:
                initialize = re.fullmatch(r'stepResults=CulsmaPipetting::(\w+)\((.*)\);',body[0][1])
                if initialize is None:
                    raise SimulationError('HAM_LOCAL_ACTION_ORDER_UNSUPPORTED')
                actions.append(self.action(initialize[1],self.arguments(initialize[2]),signatures,{}, {},positions,profile,body[0][0]))
            actions += [DecodedAction('hig_connect','Connect',body[offset+1][0]),
                        DecodedAction('hig_stopped','IsSpinning',body[offset+2][0])]
            body = body[offset+3:]
        if hhs or cytomat:
            if not actions and not processing_only:
                initialize = re.fullmatch(r'stepResults=CulsmaPipetting::(\w+)\((.*)\);',body[0][1])
                if initialize is None:
                    raise SimulationError('HAM_LOCAL_ACTION_ORDER_UNSUPPORTED')
                actions.append(self.action(initialize[1],self.arguments(initialize[2]),signatures,{}, {},positions,profile,body[0][0]))
                body=body[1:]
        if hhs and not profile.hhs_modules:
            actions.append(self.hhs_prelude(body,profile))
            body=body[4:]
        if cytomat:
            expected=f'Check("CYTOMAT_INITIALIZE",ThermoScientific_Cytomat_Interface::Initialize({profile.cytomat.port},ThermoScientific_Cytomat_Interface::CytomatType::C5,hslTrue,cytoId));cytoOpen=hslTrue;'
            if not body or body[0][1]!=expected:
                raise SimulationError('HAM_LOCAL_CYTOMAT_PRELUDE_UNSUPPORTED')
            actions.append(DecodedAction('cytomat_connect','Initialize',body[0][0]))
            body=body[1:]
        from .hhs_parallel import HHSParallelDecode
        wave_decoder = HHSParallelDecode()
        _, parallel_slots = wave_decoder.framework(source)
        block = None
        operation_profile = profile
        selected_module = None
        selected_plate = None
        selected_hhs = None
        pool_active = False
        cursor = 0
        while cursor < len(body):
            if body[cursor][1].startswith('Trace("[CULSMA_HHS_WAVE] BEGIN '):
                if block is not None or pool_active:
                    raise SimulationError('HAM_LOCAL_HHS_WAVE_ORDER_INVALID')
                decoded, consumed = wave_decoder.decode(body, cursor, profile, parallel_slots)
                actions.extend(decoded)
                cursor += consumed
                continue
            pool_selection = re.fullmatch(r'Trace\("\[CULSMA_HHS\] module=",("(?:\\.|[^"\\])*")\);', body[cursor][1])
            if pool_selection:
                from .hhs_pool import HHSPoolSimulation
                selected_hhs = json.loads(pool_selection[1])
                if block is None or pool_active or selected_module != 'hhs':
                    raise SimulationError('HAM_LOCAL_HHS_MODULE_ORDER_INVALID')
                operation_profile = HHSPoolSimulation().select(profile, selected_hhs, selected_plate)
                actions.append(replace(self.hhs_prelude(body[cursor+1:],operation_profile),
                                       module_id=selected_hhs, labware=selected_plate))
                pool_active = True
                cursor += 5
                if parallel_slots:
                    if [v for _,v in body[cursor:cursor+2]] != ['hhsActiveIds.SetSize(0);','hhsActiveIds.AddAsLast(hhsSelected);']:
                        raise SimulationError('HAM_LOCAL_HHS_WAVE_CLEANUP_INVALID')
                    cursor += 2
                continue
            if body[cursor][1] == 'HamiltonHeaterShaker3G::Terminate();hhsOpen=hslFalse;':
                if not pool_active:
                    raise SimulationError('HAM_LOCAL_HHS_MODULE_ORDER_INVALID')
                actions.append(DecodedAction('hhs_disconnect','Terminate',body[cursor][0],
                                             labware=selected_plate,module_id=selected_hhs))
                pool_active = False
                cursor += 1
                if parallel_slots:
                    if body[cursor][1] != 'hhsActiveIds.SetSize(0);':
                        raise SimulationError('HAM_LOCAL_HHS_WAVE_CLEANUP_INVALID')
                    cursor += 1
                continue
            selection = re.fullmatch(r'Trace\("\[CULSMA_LOAD\] (hig|hhs|cytomat) plate=",("(?:\\.|[^"\\])*")\);', body[cursor][1])
            if selection:
                selected_module, encoded = selection.groups()
                selected_plate = json.loads(encoded)
                module = getattr(profile, selected_module)
                if block is None or module is None or selected_plate not in (module.labwares or (module.labware,)):
                    raise SimulationError('HAM_LOCAL_PLATE_UNSUPPORTED', selected_plate)
                operation_profile = replace(profile, **{selected_module: replace(module, labware=selected_plate)})
                cursor += 1
                continue
            if hig or hhs or cytomat:
                native_start = cy_exchange and body[cursor][1].startswith('Check("SET_ENVIRONMENT",')
                fragment = exchange.batch_fragment(body,cursor,operation_profile,self) if native_start else (
                    self.cytomat_fragment(body,cursor,operation_profile) if cytomat else None)
                if fragment is None and hhs:
                    fragment = self.hhs_fragment(body,cursor,operation_profile)
                if fragment is None and hig:
                    fragment = self.motion_fragment(body,cursor,operation_profile,positions)
                if fragment is not None:
                    decoded,consumed = fragment
                    if block is None:
                        raise SimulationError('HAM_LOCAL_MOTION_BLOCK_REQUIRED')
                    if selected_module is not None:
                        decoded = [replace(action, labware=selected_plate)
                                   if action.kind.startswith(selected_module + '_') or selected_module == 'hig' or action.kind.startswith('cy_exchange_')
                                   else action for action in decoded]
                    if selected_module == 'hhs' and profile.hhs_modules:
                        if not pool_active:
                            raise SimulationError('HAM_LOCAL_HHS_MODULE_ORDER_INVALID')
                        decoded = [replace(action,module_id=selected_hhs) for action in decoded]
                    actions.extend(decoded)
                    cursor += consumed
                    continue
            line_number, line = body[cursor]
            cursor += 1
            match = re.fullmatch(r'(\w+)\.Add\(("(?:\\.|[^"\\])*"),("(?:\\.|[^"\\])*")\);', line)
            if match:
                symbol, labware, position = match.groups()
                if declarations.get(symbol) != 'sequence' or (symbol in sequences and sequences[symbol][1]):
                    raise SimulationError('HAM_LOCAL_SEQUENCE_INVALID', symbol)
                location = json.loads(labware)+'/'+json.loads(position)
                if symbol in sequences:
                    old=sequences[symbol][0]
                    sequences[symbol][0]=[*old,location] if isinstance(old,list) else [old,location]
                else:
                    sequences[symbol] = [location, False]
                continue
            match = re.fullmatch(r'(\w+)\.SetCurrentPosition\(1\);', line)
            if match:
                symbol = match[1]
                if symbol not in sequences or sequences[symbol][1]:
                    raise SimulationError('HAM_LOCAL_SEQUENCE_INVALID', symbol)
                sequences[symbol][1] = True
                continue
            match = re.fullmatch(r'(\w+)\.AddAsLast\(([^)]+)\);', line)
            if match:
                symbol = match[1]
                if declarations.get(symbol) != 'array' or len(arrays.get(symbol, [])) >= 16:
                    raise SimulationError('HAM_LOCAL_VOLUME_ARRAY_INVALID')
                arrays.setdefault(symbol, []).append(self.number(match[2]))
                continue
            match = re.fullmatch(r'CulsmaPipetting::(MountedTraverse|MountedRetract)\((.*)\);', line)
            if match:
                from .mounted_travel import decode_mounted_motion
                actions.extend(decode_mounted_motion(match[1], self.arguments(match[2]), sequences, positions, profile, line_number))
                continue
            match = re.fullmatch(r'stepResults=CulsmaPipetting::(\w+)\((.*)\);', line)
            if match:
                action = self.action(match[1], self.arguments(match[2]), signatures, sequences, arrays, positions, profile, line_number)
                actions.extend(action.channel_actions or (action,))
                if action.kind != 'initialize':
                    trace = body[cursor:cursor+(1 if batch else 3)]
                    if batch:
                        valid = len(trace) == 1 and bool(re.fullmatch(r'Trace\("\[CULSMA_BATCH\] CALL_RETURNED [^"\\]+"\);', trace[0][1]))
                    else:
                        valid = (len(trace) == 3 and trace[0][1] == 'for(resultIndex=0;resultIndex<stepResults.GetSize();resultIndex++){'
                            and bool(re.fullmatch(r'Trace\("\[CULSMA\] CALL_RETURNED [^"\\]+ '+action.kind+r'"," index=",resultIndex," value=",stepResults.GetAt\(resultIndex\)\);', trace[1][1]))
                            and trace[2][1] == '}')
                    if not valid:
                        raise SimulationError('HAM_LOCAL_HSL_UNSUPPORTED', 'Unsupported result loop')
                    cursor += len(trace)
                continue
            if batch:
                match = re.fullmatch(r'Trace\("\[CULSMA_BATCH\] STEP_(BEGIN|RETURNED) ([^"\\]+)"\);', line)
                if match:
                    if match[1] == 'BEGIN' and block is None:
                        block = match[2]
                    elif match[1] == 'RETURNED' and block == match[2] and not pool_active:
                        block = None
                        operation_profile = profile
                        selected_module = selected_plate = None
                    else:
                        raise SimulationError('HAM_LOCAL_HSL_UNSUPPORTED', 'Unbalanced step markers')
                    continue
            raise SimulationError('HAM_LOCAL_HSL_UNSUPPORTED', f'line {line_number}: {line[:80]}')
        # A non-waste ejection into a subsequent pickup position is a physical
        # rack return, not disposal. This is derived from generated commands.
        pickup_positions = {a.location for a in actions if a.kind == 'tip_pickup'}
        actions = [replace(a, parameters=(*a.parameters, ('return_to_support', 'true')))
                   if a.kind == 'tip_eject' and a.location in pickup_positions else a for a in actions]
        from .mounted_travel import validate_mounted_routes
        validate_mounted_routes(actions)
        kinds = [a.kind for a in actions if not a.kind.startswith('mounted_')]
        liquid = [kind for kind in kinds[1:] if kind in ('tip_pickup','aspirate','dispense','tip_eject')]
        lifecycle_invalid = (any(k in ('initialize', 'tip_pickup', 'aspirate', 'dispense', 'tip_eject') for k in kinds)
                             if processing_only else not kinds or kinds[0] != 'initialize' or 'initialize' in kinds[1:])
        if (pool_active or block is not None or lifecycle_invalid or len(kinds) <= 1
                or not self.valid_tip_cycles(actions)
                or (not hig and not hhs and not cytomat and len(liquid)!=len(kinds)-1)):
            raise SimulationError('HAM_LOCAL_ACTION_ORDER_UNSUPPORTED')
        if hig or hhs or cytomat:
            cleanup_line = next(n for n,line in source if line=='Cleanup();if(cleanupOk!=hslTrue){abort;}')
            if hig:
                actions.append(DecodedAction('hig_disconnect','Disconnect',cleanup_line))
            if hhs and not profile.hhs_modules:
                actions.append(DecodedAction('hhs_disconnect','Terminate',cleanup_line))
            if cytomat:
                actions.append(DecodedAction('cytomat_disconnect','Terminate',cleanup_line))
        digests = tuple(sorted((name, sha256(content).hexdigest()) for name, content in files.items()))
        digest = sha256(json.dumps(digests, separators=(',', ':')).encode()).hexdigest()
        return DecodedMethod(entrypoint, digest, digests, tuple(actions), positions)


class HamiltonTransferSimulationInteractor:
    def loadout(self, raw):
        if set(raw) != {'schema','profile','state'} or raw['schema'] != 'culsma_hamilton_local_loadout_v1':
            raise SimulationError('HAM_LOCAL_LOADOUT_INVALID')
        p = dict(raw['profile'])
        fields = set(SimulationCompatibilityProfile.__dataclass_fields__)
        if (not fields-{'hig','hhs','hhs_modules','cytomat','magnetic','cytomat_tubes','hhs_vortex','aspiration_methods','available_channels','channel_coordinates','head96_liquid_classes','tip_methods'} <= set(p) <= fields
                or type(p['channel_index']) is not int or not 1 <= p['channel_index'] <= 8):
            raise SimulationError('HAM_LOCAL_PROFILE_INVALID')
        available = p.get('available_channels', (p['channel_index'],))
        if (not isinstance(available, (tuple,list)) or not available or len(set(available)) != len(available)
                or any(type(c) is not int or not 1 <= c <= 8 for c in available)):
            raise SimulationError('HAM_LOCAL_PROFILE_INVALID', 'available_channels')
        p['available_channels'] = tuple(available)
        from .tips import load_tip_methods
        p['tip_methods'] = load_tip_methods(p.get('tip_methods', {}))
        hig = p.get('hig')
        if hig is not None:
            if (not isinstance(hig,dict) or set(hig)-{'labwares'}!={'profile_id','labware'}
                    or hig['profile_id'] not in ('m5_e4_hig_bucket0_r3','declared_simulation_fixture_r1')
                    or not isinstance(hig['labware'],str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',hig['labware'])
                    or hig['labware']=='culsma_hig_bucket0'):
                raise SimulationError('HAM_LOCAL_HIG_PROFILE_INVALID')
            p['hig'] = SimulationHiGProfile(**hig)
        hhs = p.get('hhs')
        from .hhs_pool import HHSPoolSimulation
        if hhs is not None:
            p['hhs'] = HHSPoolSimulation().profile(hhs)
        if 'hhs_modules' in p:
            p['hhs_modules'] = HHSPoolSimulation().modules(p['hhs_modules'])
        cytomat=p.get('cytomat')
        if cytomat is not None:
            if (not isinstance(cytomat,dict) or set(cytomat)-{'labwares','port','stacker','level'}!={'profile_id','labware'}
                    or cytomat['profile_id'] not in ('c5_com1_slot1_fixture_r1','c5_native_instance_exchange_v1',*EXCHANGE_LAYOUT_BODIES)
                    or (cytomat['profile_id'] in EXCHANGE_LAYOUT_BODIES and cytomat['labware']!='DWP96_D1')
                    or not isinstance(cytomat['labware'],str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',cytomat['labware'])
):
                raise SimulationError('HAM_LOCAL_CYTOMAT_PROFILE_INVALID')
            p['cytomat']=SimulationCytomatProfile(**cytomat)
        magnetic=p.get('magnetic')
        if magnetic is not None:
            from .models import SimulationMagneticProfile
            if (not isinstance(magnetic,dict) or set(magnetic)-{'labwares'}!={'profile_id','labware','module_id'}
                    or magnetic['profile_id']!='local_passive_magnet_v1'
                    or any(not isinstance(magnetic[k],str) or re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*',magnetic[k]) is None for k in ('labware','module_id'))):
                raise SimulationError('HAM_LOCAL_MAGNETIC_PROFILE_INVALID')
            p['magnetic']=SimulationMagneticProfile(**magnetic)
        for key in ('hig', 'hhs', 'cytomat', 'magnetic'):
            module = p.get(key)
            if module is not None:
                candidates = module.labwares or (module.labware,)
                if (not isinstance(candidates, (tuple, list)) or not candidates
                        or any(not isinstance(name, str) or not name for name in candidates)
                        or len(set(candidates)) != len(candidates) or module.labware not in candidates):
                    raise SimulationError('HAM_LOCAL_MODULE_PROFILE_INVALID', key)
                p[key] = replace(module, labwares=tuple(candidates))
        if p.get('hhs') is not None:
            from culsma_driver_hamilton.instruments.heater_shaker.method import HamiltonHHSMethodInteractor
            module = p['hhs']
            HamiltonHHSMethodInteractor().validate_parameters('thermal_hold', 37, 2, module.connection_type,
                module.device_count, module.device_index, module.peripherybox_node)
        if p.get('cytomat') is not None:
            module = p['cytomat']
            if (type(module.port) is not int or not 1 <= module.port <= 256
                    or type(module.stacker) is not int or module.stacker < 1
                    or type(module.level) is not int or module.level < 1):
                raise SimulationError('HAM_LOCAL_CYTOMAT_PROFILE_INVALID')
        if 'cytomat_tubes' in p:
            from .cytomat_tubes import HamiltonCytomatTubeSimulationInteractor
            p['cytomat_tubes'] = HamiltonCytomatTubeSimulationInteractor().load_profile(p['cytomat_tubes'])
        if 'hhs_vortex' in p:
            from .hhs_tube_vortex import load_hhs_vortex_positions
            p['hhs_vortex'] = load_hhs_vortex_positions(p['hhs_vortex'])
        number = HamiltonMethodDecodeInteractor().number
        for key in ('min_volume_uL','max_volume_uL','volume_resolution_uL','tip_capacity_uL'):
            p[key] = str(number(str(p[key])))
            if Decimal(p[key]) <= 0:
                raise SimulationError('HAM_LOCAL_PROFILE_INVALID', key)
        if Decimal(p['max_volume_uL']) > Decimal(p['tip_capacity_uL']):
            raise SimulationError('HAM_LOCAL_PROFILE_INVALID', 'Volume bounds')
        if not isinstance(p['profile_id'], str) or not p['profile_id']:
            raise SimulationError('HAM_LOCAL_PROFILE_INVALID')
        for key in ('liquid_classes','aspiration_heights_mm','dispense_heights_mm'):
            if not isinstance(p[key], list) or not p[key] or any(not isinstance(v, str) or not v for v in p[key]):
                raise SimulationError('HAM_LOCAL_PROFILE_INVALID', key)
            if key != 'liquid_classes' and any(number(v) < 0 for v in p[key]):
                raise SimulationError('HAM_LOCAL_PROFILE_INVALID', key)
            p[key] = tuple(p[key])
        state_raw = deepcopy(raw['state'])
        state_fields = {'vessels','aliases','available_tips','waste_positions'}
        state_fields |= {'plate_locations'} if any(v is not None for v in (hig,hhs,cytomat,magnetic)) else set()
        state_fields |= {'cytomat_slots'} if cytomat is not None or 'cytomat_tubes' in p else set()
        if set(state_raw) != state_fields:
            raise SimulationError('HAM_LOCAL_LOADOUT_INVALID')
        state = SimulationState(**state_raw)
        if (not isinstance(state.vessels, dict) or not state.vessels or not isinstance(state.aliases, dict)
                or not isinstance(state.available_tips, list) or not isinstance(state.waste_positions, list)
                or any(not isinstance(k, str) or not k for k in state.vessels)
                or any(not isinstance(v, str) for v in state.aliases.values())):
            raise SimulationError('HAM_LOCAL_LOADOUT_INVALID')
        for vessel in state.vessels.values():
            if not isinstance(vessel, dict) or set(vessel) - {'minimum_residual_uL'} != {'capacity_uL','volume_uL'}:
                raise SimulationError('HAM_LOCAL_LOADOUT_INVALID')
            capacity, volume = number(str(vessel['capacity_uL'])), number(str(vessel['volume_uL']))
            if capacity <= 0 or not 0 <= volume <= capacity:
                raise SimulationError('HAM_LOCAL_LOADOUT_INVALID', 'Vessel inventory')
            if 'minimum_residual_uL' in vessel and not 0 <= number(str(vessel['minimum_residual_uL'])) <= capacity:
                raise SimulationError('HAM_LOCAL_LOADOUT_INVALID', 'Vessel bottom reserve')
            vessel.update(capacity_uL=str(capacity), volume_uL=str(volume))
        groups = (state.aliases, state.available_tips, state.waste_positions)
        for group in groups:
            if not isinstance(group, (dict,list)) or not group or len(set(group)) != len(group):
                raise SimulationError('HAM_LOCAL_LOADOUT_INVALID', 'Position groups')
            if any(not isinstance(k,str) or not re.fullmatch(r'[^/\s]+/[^/\s]+', k) for k in group):
                raise SimulationError('HAM_LOCAL_LOADOUT_INVALID', 'Position key')
        if (set(state.aliases.values()) != set(state.vessels)
                or any(set(groups[i]) & set(groups[j]) for i in range(3) for j in range(i))):
            raise SimulationError('HAM_LOCAL_LOADOUT_INVALID', 'Aliasing or role conflict')
        if hig is not None:
            for plate in p['hig'].labwares:
                HamiltonHiGSimulationInteractor().validate_loadout(state, replace(p['hig'], labware=plate))
        if hhs is not None:
            for plate in p['hhs'].labwares:
                HamiltonHHSSimulationInteractor().validate_loadout(state, replace(p['hhs'], labware=plate))
        for module in p.get('hhs_modules', {}).values():
            for plate in module.labwares:
                HamiltonHHSSimulationInteractor().validate_loadout(state, replace(module, labware=plate))
        if cytomat is not None:
            for plate in p['cytomat'].labwares:
                HamiltonCytomatSimulationInteractor().validate_loadout(state, replace(p['cytomat'], labware=plate))
        if magnetic is not None:
            if any(state.plate_locations.get(plate) != 'deck:' + plate for plate in p['magnetic'].labwares):
                raise SimulationError('HAM_LOCAL_MAGNETIC_LOCATION_INVALID')
        return SimulationCompatibilityProfile(**p), state

    def apply(self, action, state, profile):
        if action.kind.startswith('mounted_'):
            from .mounted_travel import apply_mounted_motion
            return apply_mounted_motion(action, state)
        if action.channel_index:
            from .channels import apply_channel_action
            return apply_channel_action(self,action,state,profile)
        return self.apply_scalar(action,state,profile)

    def apply_scalar(self, action, state, profile):
        """One transition; validate completely before changing this action's state."""
        evidence = {}
        volume = Decimal(action.volume_uL)
        from .mixing import HamiltonMixSimulation
        mix = action.kind == 'aspirate' and HamiltonMixSimulation().requested(dict(action.parameters))
        if mix:
            cycles, volume = HamiltonMixSimulation().validate(dict(action.parameters), volume, profile)
        held = Decimal(state.channel_volume_uL)
        if not volume.is_finite() or not held.is_finite() or held < 0:
            raise SimulationError('HAM_LOCAL_STATE_INVALID')
        if action.kind in ('aspirate','dispense') and (
                not 0 < volume <= Decimal(profile.max_volume_uL)
                or volume % Decimal(profile.volume_resolution_uL)):
            raise SimulationError('HAM_LOCAL_VOLUME_OUT_OF_RANGE')
        if action.kind == 'initialize':
            if state.tip_attached or held:
                raise SimulationError('HAM_LOCAL_INITIALIZATION_UNSAFE')
        elif action.kind == 'tip_pickup':
            params = dict(action.parameters)
            if params.get('first_mounted_channel') == str(action.channel_index):
                support = set(json.loads(params['full_pickup_support']))
                expected = set(json.loads(params['mounted_positions']))
                if support & set(state.available_tips) != expected:
                    raise SimulationError('HAM_LOCAL_TIP_PATTERN_MISMATCH')
            if state.tip_attached or action.location not in state.available_tips:
                raise SimulationError('HAM_LOCAL_TIP_UNAVAILABLE')
            state.available_tips.remove(action.location)
            identity = state.returned_tip_origins.pop(action.location, action.location)
            evidence['fresh_tip'] = identity not in state.used_tips
            if evidence['fresh_tip']:
                state.used_tips.append(identity)
            state.tip_identity = identity
            state.tip_attached = True
        elif action.kind in ('aspirate','dispense'):
            if not state.tip_attached or action.location not in state.aliases:
                raise SimulationError('HAM_LOCAL_LIQUID_LOCATION_INVALID')
            labware = action.location.split('/')[0]
            if labware in state.plate_locations and state.plate_locations[labware]!='deck:'+labware:
                magnetic=profile.magnetic
                if (magnetic is None or labware not in (magnetic.labwares or (magnetic.labware,))
                        or state.plate_locations[labware]!='module:'+magnetic.module_id
                        or not state.magnetic_waited or dict(action.parameters).get('magnetic_producer')!=state.magnetic_producer):
                    raise SimulationError('HAM_LOCAL_PLATE_NOT_ON_DECK')
            vessel = state.vessels[state.aliases[action.location]]
            inventory, capacity = Decimal(vessel['volume_uL']), Decimal(vessel['capacity_uL'])
            if action.kind == 'aspirate':
                from .tips import validate_tip_aspiration
                validate_tip_aspiration(profile, state.tip_identity, volume, held,
                                        dict(action.parameters).get('liquidClass'))
                if mix and held:
                    raise SimulationError('HAM_LOCAL_MIX_INVALID', 'Mix starts with liquid retained in tip')
                remaining = remaining_after_aspiration(inventory, volume)
                if remaining < 0 or held+volume > Decimal(profile.tip_capacity_uL):
                    raise SimulationError('HAM_LOCAL_INVENTORY_INSUFFICIENT')
                if profile.aspiration_methods:
                    from .aspiration import verify_aspiration
                    verifier = HamiltonMixSimulation().verify_aspiration if mix else verify_aspiration
                    verifier(action, state, profile, inventory, volume)
                if mix:
                    evidence.update(mix_cycles=cycles, mix_volume_uL=str(volume), main_aspiration_uL='0', volume_measured=False)
                else:
                    inventory, held = remaining, held+volume
            else:
                if held < volume or inventory+volume > capacity:
                    raise SimulationError('HAM_LOCAL_DISPENSE_INVALID')
                inventory, held = inventory+volume, held-volume
            vessel['volume_uL'] = str(inventory)
            state.channel_volume_uL = str(held)
        elif action.kind == 'tip_eject':
            returned = dict(action.parameters).get('return_to_support') == 'true'
            if (not state.tip_attached or held or (not returned and action.location not in state.waste_positions)
                    or (returned and action.location in state.available_tips)):
                raise SimulationError('HAM_LOCAL_EJECT_INVALID')
            if returned and action.location == state.tip_identity:
                # A spent tip at its own origin is occupied, never a new pickup candidate.
                evidence['returned_to_origin'] = True
            elif returned:
                # A staging move transfers an unused tip to a different support.
                state.available_tips.append(action.location)
                state.returned_tip_origins[action.location] = state.tip_identity or action.location
            state.tip_attached = False
            state.tip_identity = None
        else:
            raise SimulationError('HAM_LOCAL_ACTION_UNSUPPORTED')
        state.revision += 1
        return {'kind':action.kind, 'function':action.function, 'line':action.line,
                'location':action.location, 'volume_uL':action.volume_uL,
                'parameters':dict(action.parameters), 'status':'returned', 'revision':state.revision, **evidence}


class HamiltonHiGSimulationInteractor:
    """Independent rotor rules for the observed transport and declared-fixture profiles."""

    def validate_loadout(self, state, profile):
        places = state.plate_locations
        if (not isinstance(places,dict) or profile.labware not in places
                or any(not isinstance(p,str) or not p or not isinstance(v,str)
                       or v not in ('deck:'+p,'module:hig') for p,v in places.items())
                or len(set(places.values()))!=len(places)
                or not any(k.startswith(profile.labware+'/') for k in state.aliases)):
            raise SimulationError('HAM_LOCAL_PLATE_LOADOUT_INVALID')

    def require_stopped(self, state):
        if not state.hig_connected or state.hig_spinning:
            raise SimulationError('HAM_LOCAL_HIG_NOT_STOPPED')

    def apply(self, action, state, profile):
        if profile.hig is None:
            raise SimulationError('HAM_LOCAL_HIG_PROFILE_REQUIRED')
        kind, params = action.kind, dict(action.parameters)
        if state.tip_attached or Decimal(state.channel_volume_uL):
            raise SimulationError('HAM_LOCAL_MOTION_PIPETTOR_BUSY')
        skipped = False
        if kind=='gripper_park':
            if state.gripper_plate is not None:
                raise SimulationError('HAM_LOCAL_GRIPPER_OCCUPIED')
        elif kind=='hig_connect':
            if state.hig_connected:
                raise SimulationError('HAM_LOCAL_HIG_ALREADY_CONNECTED')
            state.hig_connected = True
            state.hig_homed = False
        else:
            if kind!='spin_wait':
                self.require_stopped(state)
            if kind=='hig_stopped' or kind=='hig_check_error':
                pass
            elif kind=='hig_home_empty_once':
                if not state.hig_homed:
                    if 'module:hig' in state.plate_locations.values() or state.gripper_plate is not None:
                        raise SimulationError('HAM_LOCAL_HIG_HOME_LOADED')
                    state.hig_homed = True
                else:
                    skipped = True
            elif kind in ('hig_fixture_enter','hig_fixture_leave'):
                plate=profile.hig.labware
                source,target = ('deck:'+plate,'module:hig') if kind.endswith('enter') else ('module:hig','deck:'+plate)
                if (profile.hig.profile_id!='declared_simulation_fixture_r1' or not state.hig_homed
                        or state.hig_shield_open or state.gripper_plate is not None
                        or state.plate_locations.get(plate)!=source or target in state.plate_locations.values()
                        or state.hhs_locked or state.hhs_shaking_rpm or state.hhs_temperature_setpoint is not None):
                    raise SimulationError('HAM_LOCAL_HIG_FIXTURE_UNSAFE')
                state.plate_locations[plate]=target
            elif kind in ('hig_open','hig_close'):
                if state.gripper_plate is not None:
                    raise SimulationError('HAM_LOCAL_GRIPPER_OCCUPIED')
                if any(Decimal(v) for v in state.deck_offsets_mm.values()):
                    raise SimulationError('HAM_LOCAL_DECK_OFFSET_INVALID')
                if kind=='hig_open' and not state.hig_homed:
                    raise SimulationError('HAM_LOCAL_HIG_NOT_HOMED')
                state.hig_shield_open = kind=='hig_open'
            elif kind=='deck_offset':
                if action.location!=profile.hig.labware or params.get('delta') not in ('-5','5'):
                    raise SimulationError('HAM_LOCAL_DECK_OFFSET_UNSUPPORTED')
                old = Decimal(state.deck_offsets_mm.get(action.location,'0'))
                delta = Decimal(params['delta'])
                if (delta==-5 and old!=0) or (delta==5 and old!=-5) or not state.hig_shield_open:
                    raise SimulationError('HAM_LOCAL_DECK_OFFSET_INVALID')
                state.deck_offsets_mm[action.location] = str(old+delta)
            elif kind in ('plate_get','plate_put'):
                plate = params.get('plate')
                if plate!=profile.hig.labware or not state.hig_shield_open or not state.hig_homed:
                    raise SimulationError('HAM_LOCAL_PLATE_ROUTE_INVALID')
                endpoint = 'module:hig' if action.location=='culsma_hig_bucket0' else 'deck:'+action.location
                if endpoint not in ('module:hig','deck:'+plate) or state.deck_offsets_mm.get(plate)!='-5':
                    raise SimulationError('HAM_LOCAL_PLATE_ROUTE_INVALID')
                if kind=='plate_get':
                    if state.gripper_plate is not None or state.plate_locations.get(plate)!=endpoint:
                        raise SimulationError('HAM_LOCAL_PLATE_SOURCE_INVALID')
                    state.plate_locations[plate] = 'gripper'
                    state.gripper_plate = plate
                else:
                    if (state.gripper_plate!=plate or state.plate_locations.get(plate)!='gripper'
                            or endpoint in state.plate_locations.values()):
                        raise SimulationError('HAM_LOCAL_PLATE_DESTINATION_OCCUPIED')
                    state.plate_locations[plate] = endpoint
                    state.gripper_plate = None
            elif kind=='spin_start':
                if (not state.hig_homed or state.hig_shield_open or state.gripper_plate is not None
                        or state.plate_locations.get(profile.hig.labware)!='module:hig'
                        or any(Decimal(v) for v in state.deck_offsets_mm.values())):
                    raise SimulationError('HAM_LOCAL_HIG_SPIN_UNSAFE')
                values = [HamiltonMethodDecodeInteractor().number(params[k]) for k in ('gs','acceleration','deceleration','seconds')]
                gs,accel,decel,seconds = values
                if not 250<=gs<=5000 or not 1<=accel<=100 or not 1<=decel<=100 or not 0<seconds<=3600:
                    raise SimulationError('HAM_LOCAL_HIG_PARAMETER_UNSUPPORTED')
                state.hig_spinning = True
                state.active_spin_parameters = dict(params)
            elif kind=='spin_wait':
                if not state.hig_connected or not state.hig_spinning or params!=state.active_spin_parameters:
                    raise SimulationError('HAM_LOCAL_HIG_NOT_SPINNING')
                seconds = HamiltonMethodDecodeInteractor().number(params['seconds'])
                if not 0<seconds<=3600:
                    raise SimulationError('HAM_LOCAL_HIG_PARAMETER_UNSUPPORTED')
                state.virtual_time_seconds = str(Decimal(state.virtual_time_seconds)+seconds)
                state.hig_spinning = False
                state.active_spin_parameters = {}
                state.spin_count += 1
            elif kind=='hig_disconnect':
                if (state.hig_shield_open or state.gripper_plate is not None
                        or any(Decimal(v) for v in state.deck_offsets_mm.values())
                        or state.plate_locations.get(profile.hig.labware)!='deck:'+profile.hig.labware):
                    raise SimulationError('HAM_LOCAL_HIG_CLEANUP_UNSAFE')
                state.hig_connected = False
            else:
                raise SimulationError('HAM_LOCAL_HIG_ACTION_UNSUPPORTED')
        state.revision += 1
        return {'kind':kind,'function':action.function,'line':action.line,'location':action.location,
                'volume_uL':action.volume_uL,'parameters':params,'status':'skipped' if skipped else 'returned',
                'revision':state.revision}


class HamiltonHHSSimulationInteractor:
    """Command-state model; declared fixture exposure is not physical transport."""

    def validate_loadout(self, state, profile):
        if (not isinstance(state.plate_locations,dict)
                or state.plate_locations.get(profile.labware)!='deck:'+profile.labware
                or not any(k.startswith(profile.labware+'/') for k in state.aliases)):
            raise SimulationError('HAM_LOCAL_HHS_LOADOUT_INVALID')

    def apply(self, action, state, profile):
        tube = bool(action.location)
        if tube:
            if action.location not in (profile.hhs_vortex or ()) or action.location not in state.aliases:
                raise SimulationError('HAM_LOCAL_HHS_VORTEX_LOADOUT_INVALID')
            fixture = action.location
        elif profile.hhs is not None:
            fixture = profile.hhs.labware
        else:
            raise SimulationError('HAM_LOCAL_HHS_PROFILE_REQUIRED')
        kind,params = action.kind,dict(action.parameters)
        deck_location = 'deck:' + fixture
        if state.tip_attached or Decimal(state.channel_volume_uL) or state.gripper_plate is not None:
            raise SimulationError('HAM_LOCAL_HHS_PIPETTOR_BUSY')
        busy = state.hhs_shaking_rpm or state.hhs_temperature_setpoint is not None or state.hhs_timer_seconds is not None
        if kind=='hhs_connect':
            expected = {'fixture': 'tube'} if tube else {'device': str(profile.hhs.device_index)}
            if state.hhs_connected or busy or state.hhs_locked or params != expected:
                raise SimulationError('HAM_LOCAL_HHS_CONNECTION_INVALID')
            state.hhs_connected=True
            state.hhs_module_id=action.module_id
        else:
            if not state.hhs_connected or state.hhs_module_id != action.module_id:
                raise SimulationError('HAM_LOCAL_HHS_NOT_CONNECTED')
            location = state.plate_locations.get(fixture, deck_location if tube else None)
            if kind=='hhs_fixture_enter':
                if (busy or state.hhs_locked or location != deck_location or state.hig_spinning
                        or 'module:hhs' in state.plate_locations.values()):
                    raise SimulationError('HAM_LOCAL_HHS_FIXTURE_UNSAFE')
                state.plate_locations[fixture]='module:hhs'
            elif kind in ('hhs_fixture_leave','hhs_disconnect'):
                expected='module:hhs' if kind=='hhs_fixture_leave' else deck_location
                if busy or state.hhs_locked or location!=expected:
                    raise SimulationError('HAM_LOCAL_HHS_CLEANUP_UNSAFE')
                if kind=='hhs_fixture_leave':
                    if tube:
                        del state.plate_locations[fixture]
                    else:
                        state.plate_locations[fixture] = deck_location
                    state.hhs_cycle_count+=1
                else:
                    state.hhs_connected=False
                    state.hhs_module_id=''
            else:
                if location!='module:hhs':
                    raise SimulationError('HAM_LOCAL_HHS_PLATE_NOT_LOADED')
                if kind=='hhs_stop_shaker':
                    state.hhs_shaking_rpm=0
                elif kind=='hhs_stop_heat':
                    state.hhs_temperature_setpoint=None
                    state.hhs_temperature_acknowledged=False
                elif kind=='hhs_lock':
                    if params not in ({'locked':'1'},{'locked':'0'}) or (params['locked']=='0' and busy):
                        raise SimulationError('HAM_LOCAL_HHS_UNLOCK_UNSAFE')
                    state.hhs_locked=params['locked']=='1'
                elif kind in ('hhs_start_heat','hhs_start_shaker'):
                    value=HamiltonMethodDecodeInteractor().number(params.get('temperature' if kind=='hhs_start_heat' else 'rpm',''))
                    valid = 25<=value<=95 if kind=='hhs_start_heat' else 100<=value<=2500 and value==int(value)
                    # Heat is established first; shaking may start while temperature is maintained.
                    conflicts = (busy if kind == 'hhs_start_heat' else
                        state.hhs_shaking_rpm != 0 or state.hhs_timer_seconds is not None
                        or (state.hhs_temperature_setpoint is not None and not state.hhs_temperature_acknowledged))
                    if not state.hhs_locked or conflicts or not valid:
                        raise SimulationError('HAM_LOCAL_HHS_START_UNSAFE')
                    if kind=='hhs_start_heat':
                        state.hhs_temperature_setpoint=str(value)
                        state.hhs_temperature_acknowledged=False
                    else:
                        state.hhs_shaking_rpm=int(value)
                elif kind=='hhs_wait_temperature':
                    if not state.hhs_locked or state.hhs_temperature_setpoint is None:
                        raise SimulationError('HAM_LOCAL_HHS_HEAT_NOT_ACTIVE')
                    state.hhs_temperature_acknowledged=True
                elif kind=='hhs_timer_start':
                    seconds=HamiltonMethodDecodeInteractor().number(params.get('seconds',''))
                    if (not state.hhs_locked or not busy or state.hhs_timer_seconds is not None
                            or not 0<seconds<=3600 or (state.hhs_temperature_setpoint is not None
                            and not state.hhs_temperature_acknowledged)):
                        raise SimulationError('HAM_LOCAL_HHS_TIMER_UNSAFE')
                    state.hhs_timer_seconds=str(seconds)
                elif kind=='hhs_timer_wait':
                    if (not state.hhs_locked or state.hhs_timer_seconds is None
                            or not (state.hhs_shaking_rpm or state.hhs_temperature_setpoint is not None)):
                        raise SimulationError('HAM_LOCAL_HHS_TIMER_NOT_ACTIVE')
                    state.virtual_time_seconds=str(Decimal(state.virtual_time_seconds)+Decimal(state.hhs_timer_seconds))
                    state.hhs_timer_seconds=None
                else:
                    raise SimulationError('HAM_LOCAL_HHS_ACTION_UNSUPPORTED')
        state.revision+=1
        return {'kind':kind,'function':action.function,'line':action.line,'location':action.location,
            'volume_uL':action.volume_uL,'parameters':params,'status':'returned','revision':state.revision}


class HamiltonCytomatSimulationInteractor:
    """C5 command/slot state with explicit fixture exchange and fixed stub readback."""

    def validate_loadout(self,state,profile):
        exchange = 'deck:DWP96_CY' if profile.profile_id in (*EXCHANGE_LAYOUT_BODIES, 'c5_native_instance_exchange_v1') else None
        if (not isinstance(state.plate_locations,dict)
                or state.plate_locations.get(profile.labware)!='deck:'+profile.labware
                or any(not isinstance(k,str) or not k or (v!='deck:'+k and not (exchange is not None and v==exchange))
                       for k,v in state.plate_locations.items())
                or len(set(state.plate_locations.values())) != len(state.plate_locations)
                or not any(k.startswith(profile.labware+'/') for k in state.aliases)
                or not isinstance(state.cytomat_slots,dict) or not set(state.cytomat_slots)<={'1:1'}
                or any(not isinstance(v,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',v)
                       or v==profile.labware for v in state.cytomat_slots.values())):
            raise SimulationError('HAM_LOCAL_CYTOMAT_LOADOUT_INVALID')

    def apply(self,action,state,profile):
        if profile.cytomat is None:
            raise SimulationError('HAM_LOCAL_CYTOMAT_PROFILE_REQUIRED')
        kind,params,plate=action.kind,dict(action.parameters),profile.cytomat.labware
        slot=f'{profile.cytomat.stacker}:{profile.cytomat.level}';location=state.plate_locations.get(plate)
        exchange = 'deck:DWP96_CY' if profile.cytomat.profile_id in (*EXCHANGE_LAYOUT_BODIES, 'c5_native_instance_exchange_v1') else 'deck:'+plate
        if (state.tip_attached or Decimal(state.channel_volume_uL) or state.gripper_plate is not None
                or state.hig_spinning or state.hhs_locked or state.hhs_shaking_rpm
                or state.hhs_temperature_setpoint is not None):
            raise SimulationError('HAM_LOCAL_CYTOMAT_DEVICE_BUSY')
        if kind=='cytomat_connect':
            if state.cytomat_connected or state.cytomat_timer_seconds is not None or location!='deck:'+plate:
                raise SimulationError('HAM_LOCAL_CYTOMAT_CONNECTION_INVALID')
            state.cytomat_connected=True
        else:
            if not state.cytomat_connected:
                raise SimulationError('HAM_LOCAL_CYTOMAT_NOT_CONNECTED')
            if kind=='cytomat_set_environment':
                if (set(params)!={'temperature','humidity','co2','o2'} or location!='deck:'+plate
                        or state.cytomat_timer_seconds is not None):
                    raise SimulationError('HAM_LOCAL_CYTOMAT_ENVIRONMENT_UNSAFE')
                values=[HamiltonMethodDecodeInteractor().number(params[k]) for k in ('temperature','humidity','co2','o2')]
                if not 25<=values[0]<=50 or any(not 0<=v<=100 for v in values[1:]):
                    raise SimulationError('HAM_LOCAL_CYTOMAT_ENVIRONMENT_UNSUPPORTED')
                state.cytomat_environment=dict(params)
                state.cytomat_readback={}
            elif kind=='cytomat_read_environment':
                if not state.cytomat_environment:
                    raise SimulationError('HAM_LOCAL_CYTOMAT_ENVIRONMENT_REQUIRED')
                state.cytomat_readback=dict(CYTOMAT_FIXED_READBACK)
            elif kind=='cytomat_store':
                if (action.location!=slot or slot in state.cytomat_slots or location!=exchange
                        or not state.cytomat_environment or not state.cytomat_readback
                        or state.cytomat_timer_seconds is not None):
                    raise SimulationError('HAM_LOCAL_CYTOMAT_STORE_UNSAFE')
                state.cytomat_slots[slot]=plate
                state.plate_locations[plate]='module:cytomat:'+slot
                state.cytomat_hold_completed=False
            elif kind in ('cytomat_timer_start','cytomat_timer_wait','cytomat_retrieve'):
                if state.cytomat_slots.get(slot)!=plate or location!='module:cytomat:'+slot:
                    raise SimulationError('HAM_LOCAL_CYTOMAT_PLATE_NOT_STORED')
                if kind=='cytomat_timer_start':
                    seconds=HamiltonMethodDecodeInteractor().number(params.get('seconds',''))
                    if state.cytomat_timer_seconds is not None or not 0<seconds<=3600:
                        raise SimulationError('HAM_LOCAL_CYTOMAT_TIMER_UNSAFE')
                    state.cytomat_timer_seconds=str(seconds)
                    state.cytomat_hold_completed=False
                elif kind=='cytomat_timer_wait':
                    if state.cytomat_timer_seconds is None or state.cytomat_hold_completed:
                        raise SimulationError('HAM_LOCAL_CYTOMAT_TIMER_NOT_ACTIVE')
                    state.virtual_time_seconds=str(Decimal(state.virtual_time_seconds)+Decimal(state.cytomat_timer_seconds))
                    state.cytomat_timer_seconds=None
                    state.cytomat_hold_completed=True
                else:
                    if (action.location!=slot or state.cytomat_timer_seconds is not None or not state.cytomat_hold_completed
                            or exchange in state.plate_locations.values()):
                        raise SimulationError('HAM_LOCAL_CYTOMAT_RETRIEVE_UNSAFE')
                    del state.cytomat_slots[slot]
                    state.plate_locations[plate]=exchange
                    state.cytomat_hold_completed=False
                    state.cytomat_cycle_count+=1
            elif kind=='cytomat_disconnect':
                if (location!='deck:'+plate or plate in state.cytomat_slots.values()
                        or state.cytomat_timer_seconds is not None or state.cytomat_hold_completed):
                    raise SimulationError('HAM_LOCAL_CYTOMAT_CLEANUP_UNSAFE')
                state.cytomat_connected=False
            else:
                raise SimulationError('HAM_LOCAL_CYTOMAT_ACTION_UNSUPPORTED')
        state.revision+=1
        return {'kind':kind,'function':action.function,'line':action.line,'location':action.location,
            'volume_uL':action.volume_uL,'parameters':params,'status':'returned','revision':state.revision}


class HamiltonLocalSimulationInteractor:
    # Both persistent stations and isolated runs use HamiltonMethodDecodeInteractor.
    # It decodes native processing in a method envelope, even for one operation.
    processing_requires_native_batch = True
    supports_local_magnetic = True
    supports_local_cytomat_tubes = True
    supports_tip_loads = True

    @property
    def tip_loads(self):
        return HamiltonTipLoadSimulationInteractor(self)
    def __init__(self, repository: HamiltonSimulationRepositoryPort, loadout_path,
                 decoder=None, transfer=None, interrupt_after=None, hig=None, hhs=None, cytomat=None):
        self.repository, self.loadout_path = repository, Path(loadout_path)
        self.decoder = decoder or HamiltonMethodDecodeInteractor()
        self.transfer = transfer or HamiltonTransferSimulationInteractor()
        self.hig = hig or HamiltonHiGSimulationInteractor()
        self.hhs = hhs or HamiltonHHSSimulationInteractor()
        self.cytomat = cytomat or HamiltonCytomatSimulationInteractor()
        if interrupt_after is not None and (type(interrupt_after) is not int or interrupt_after < 0):
            raise ValueError('Nonnegative deterministic interruption point required')
        self.interrupt_after = interrupt_after
        self.station_aspiration_methods = ()

    def set_station_aspiration_methods(self, rules):
        self.station_aspiration_methods = tuple(deepcopy(rules))

    def initialize(self):
        raw = self.repository.read_loadout(self.loadout_path)
        profile, initial = self.transfer.loadout(raw)
        if self.station_aspiration_methods:
            from dataclasses import replace
            if profile.aspiration_methods and tuple(profile.aspiration_methods) != self.station_aspiration_methods:
                raise SimulationError('HAM_LOCAL_ASPIRATION_PROFILE_CONFLICT')
            profile = replace(profile, aspiration_methods=self.station_aspiration_methods)
        fingerprint = sha256(json.dumps(raw,sort_keys=True,allow_nan=False).encode()).hexdigest()
        ledger = self.repository.load()
        if ledger is None:
            ledger = {'schema':'culsma_hamilton_local_state_v1', 'loadout_sha256':fingerprint,
                      'state':asdict(initial), 'attempts':{}}
            self.repository.save(ledger)
        if ledger.get('schema') != 'culsma_hamilton_local_state_v1' or ledger.get('loadout_sha256') != fingerprint:
            raise SimulationError('HAM_LOCAL_LOADOUT_CHANGED')
        return profile, ledger

    def require_ready(self, ledger):
        if ledger['state']['blocked'] or any(r['outcome'] == 'running' for r in ledger['attempts'].values()):
            raise SimulationError('HAM_LOCAL_STATION_ISOLATED')

    def check_ready(self):
        with self.repository.lock():
            _, ledger = self.initialize()
            self.require_ready(ledger)

    def validate(self, prepared):
        if prepared.mode != 'simulation':
            raise SimulationError('HAM_LOCAL_SIMULATION_REQUIRED')
        with self.repository.lock():
            profile, ledger = self.initialize()
            self.require_ready(ledger)
            method = self.decoder.decode(prepared.artifacts, prepared.report['entrypoint'], profile)
            self.preview(method, ledger, profile)

    def action_handler(self, action):
        if dict(action.parameters).get('parallel') == '1':
            from .hhs_parallel import HHSParallelSimulation
            return HHSParallelSimulation()
        if action.kind.startswith('cy_tube_'):
            from .cytomat_tubes import HamiltonCytomatTubeSimulationInteractor
            return HamiltonCytomatTubeSimulationInteractor()
        if action.kind.startswith('cy_exchange_'):
            from .cytomat_exchange import HamiltonCytomatExchangeSimulationInteractor
            return HamiltonCytomatExchangeSimulationInteractor()
        if action.kind.startswith('magnetic_'):return HamiltonMagneticSimulationInteractor()
        if action.kind in ('initialize','tip_pickup','aspirate','dispense','tip_eject'):
            return self.transfer
        if action.kind.startswith('hhs_'):
            return self.hhs
        if action.kind.startswith('cytomat_'):
            return self.cytomat
        return self.hig

    def action_profile(self, action, profile):
        plate = action.labware
        if action.module_id:
            from .hhs_pool import HHSPoolSimulation
            return HHSPoolSimulation().select(profile, action.module_id, plate)
        if not plate:
            return profile
        key = 'hhs' if action.kind.startswith('hhs_') else 'cytomat' if action.kind.startswith(('cytomat_', 'cy_exchange_')) else 'hig'
        module = getattr(profile, key)
        if module is None or plate not in (module.labwares or (module.labware,)):
            raise SimulationError('HAM_LOCAL_PLATE_UNSUPPORTED', str(plate))
        return replace(profile, **{key: replace(module, labware=plate)})

    def preview(self, method, ledger, profile):
        """Check the complete native method against a copy of current model state.

        This predicts local model admissibility only, never physical loading or
        execution success. No attempt, consumption or receipt is persisted.
        """
        state = SimulationState(**deepcopy(ledger['state']))
        for action in method.actions:
            self.action_handler(action).apply(action, state, self.action_profile(action, profile))
        return state

    def execute_bundle(self, directory, entrypoint, attempt_id):
        """Public port for an Agent-owned immutable snapshot; no Agent dependency."""
        prepared=SimulationBundleRequest(self.repository.read_artifacts(directory),{'entrypoint':entrypoint})
        return self.execute(prepared,attempt_id)

    def execute(self, prepared, attempt_id):
        if not isinstance(attempt_id,str) or not attempt_id:
            raise SimulationError('HAM_LOCAL_ATTEMPT_INVALID')
        if prepared.mode != 'simulation':
            return HamiltonOperationOutcome('rejected', {'source':'local_model','vendor_simulation':False,
                'diagnostic':'HAM_LOCAL_SIMULATION_REQUIRED'})
        with self.repository.lock():
            profile, ledger = self.initialize()
            try:
                method = self.decoder.decode(prepared.artifacts, prepared.report['entrypoint'], profile)
            except ValueError as error:
                return HamiltonOperationOutcome('rejected', {'source':'local_model','vendor_simulation':False,
                    'diagnostic':getattr(error,'code','HAM_LOCAL_DECODE_REJECTED')})
            previous = ledger['attempts'].get(attempt_id)
            if previous is not None:
                if previous['bundle_sha256'] != method.bundle_sha256:
                    raise SimulationError('HAM_LOCAL_ATTEMPT_IDENTITY_MISMATCH')
                return self.outcome(method, attempt_id, previous, ledger)
            self.require_ready(ledger)
            state = SimulationState(**deepcopy(ledger['state']))
            needed = {a.location for a in method.actions if a.kind in ('tip_pickup','aspirate','dispense','tip_eject')}
            planned_returns = {a.location for a in method.actions if dict(a.parameters).get('return_to_support') == 'true'}
            if not needed <= set(state.aliases) | set(state.available_tips) | set(state.used_tips) | set(state.waste_positions) | planned_returns:
                return HamiltonOperationOutcome('rejected', {'source':'local_model','vendor_simulation':False,
                    'diagnostic':'HAM_LOCAL_LOADOUT_POSITION_MISSING'})
            record = {'bundle_sha256':method.bundle_sha256,'outcome':'running','consumed_tips':0,'events':[],
                      'diagnostic':'HAM_LOCAL_EXECUTION_UNCONFIRMED','state_revision':state.revision}
            ledger['attempts'][attempt_id] = record
            self.repository.save(ledger)  # Persist claim before the first state transition.
            try:
                for action in method.actions:
                    if self.interrupt_after == len(record['events']):
                        raise SimulationError('HAM_LOCAL_INJECTED_INTERRUPTION')
                    event = self.action_handler(action).apply(action, state, self.action_profile(action, profile))
                    if action.module_id:
                        event['module_id'] = action.module_id
                    if action.labware:
                        event['labware'] = action.labware
                    record['events'].append(event)
                    record['consumed_tips'] += int(action.kind == 'tip_pickup' and event.get('fresh_tip', True))
                    record['state_revision'] = state.revision
                    ledger['state'] = asdict(state)
                    self.repository.save(ledger)
                record.update(outcome='completed',diagnostic='HAM_LOCAL_MODEL_COMPLETED')
            except SimulationError as error:
                state.blocked = True
                ledger['state'] = asdict(state)
                record.update(outcome='unknown',diagnostic=error.code)
            self.repository.save(ledger)
            return self.outcome(method, attempt_id, record, ledger)

    def outcome(self, method, attempt_id, record, ledger):
        result = SimulationResult(record['outcome'] if record['outcome'] != 'running' else 'unknown',
            {'schema':'culsma_hamilton_local_receipt_v1','source':'local_model','vendor_simulation':False,
             'physical_execution':False,'attempt_id':attempt_id,'bundle_sha256':method.bundle_sha256,
             'files':dict(method.files),'entrypoint':method.entrypoint,'diagnostic':record['diagnostic'],
             'action_results':deepcopy(record['events']),'state_revision':record['state_revision'],
             'feedback_scope':'batch' if method.entrypoint == 'execution_batch_generated.hsl' else method.completion_unit,
             'inventory_observation':'local_model_only'}, record['consumed_tips'])
        return HamiltonOperationOutcome(result.outcome, result.evidence, result.consumed_tips)

    def snapshot(self):
        with self.repository.lock():
            _, ledger = self.initialize()
            return deepcopy(ledger)

    def close(self):
        pass


class HamiltonTipLoadSimulationInteractor:
    """Atomic simulation inventory load events; execution attempts and liquids are immutable here."""
    def __init__(self, model):
        self.model = model

    def snapshot(self, resource):
        with self.model.repository.lock():
            _, ledger = self.model.initialize()
            return self.describe(ledger, resource)

    def describe(self, ledger, resource):
        prefix = resource + '/'
        state = ledger['state']
        current = ledger.get('tip_loads', {}).get(resource, {'load_id':'initial'})
        result = {'load_id':current['load_id'], 'revision':state['revision'],
            'available':[p[len(prefix):] for p in state['available_tips'] if p.startswith(prefix)],
            'used':[p[len(prefix):] for p in state['used_tips'] if p.startswith(prefix)],
            'ready':not state['blocked'] and not state.get('tip_attached')
                and not any(r['outcome']=='running' for r in ledger['attempts'].values())}
        result['token'] = sha256(json.dumps(result,sort_keys=True).encode()).hexdigest()
        return result

    def receipt(self, request_id, expected_token, resource):
        with self.model.repository.lock():
            _, ledger = self.model.initialize()
            for event in ledger.get('tip_load_events', []):
                if event['request_id'] == request_id:
                    return deepcopy(event)
            if self.describe(ledger, resource)['token'] == expected_token:
                return {'request_id':request_id,'status':'not_applied','source':'local_model','physical_observation':False}
            return None

    def replace(self, request_id, expected_token, resource, positions, *, position_choices=None):
        from ..diagnostics.definitions import HamiltonDiagnosticCode
        from ..diagnostics.reporting import HamiltonDiagnostics
        with self.model.repository.lock():
            _, ledger = self.model.initialize()
            for event in ledger.get('tip_load_events', []):
                if event['request_id'] == request_id:
                    if (event['resource_id'],event['expected_token'],event['positions']) != (resource,expected_token,positions):
                        code = HamiltonDiagnosticCode.LOCAL_LOAD_CONFLICT
                        error = SimulationError(code.value)
                        error.diagnostics = HamiltonDiagnostics.load_rejection(code, request_id, resource).get('diagnostics', ())
                        raise error
                    return deepcopy(event)
            before = self.describe(ledger, resource)
            if before['token'] != expected_token or not before['ready']:
                conditions = dict(stale=before['token'] != expected_token,
                    blocked=bool(ledger['state']['blocked']), tip_attached=bool(ledger['state'].get('tip_attached')),
                    running=any(row['outcome'] == 'running' for row in ledger['attempts'].values()))
                return HamiltonDiagnostics.load_rejection(HamiltonDiagnosticCode.LOCAL_LOAD_STALE,
                                                          request_id, resource, conditions=conditions)
            if (not isinstance(positions,list) or len(positions)!=len(set(positions))
                    or any(not isinstance(p,str) or not p for p in positions)):
                return HamiltonDiagnostics.load_rejection(HamiltonDiagnosticCode.LOCAL_POSITIONS_INVALID, request_id, resource)
            prefix=resource+'/'
            known=set(before['available'])|set(before['used'])
            # Legacy callers know only modelled stock. Operator updates supply the
            # installed rack's address domain, independently of stock history.
            for event in ledger.get('tip_load_events',[]):
                if event['resource_id']==resource:
                    known.update(event['positions']);known.update(event['previous']['available']);known.update(event['previous']['used'])
            if position_choices is not None:
                known = set(position_choices)
            if not set(positions)<=known:
                return HamiltonDiagnostics.load_rejection(HamiltonDiagnosticCode.LOCAL_UNMODELLED, request_id, resource)
            event={'request_id':request_id,'load_id':request_id,'status':'applied', 'resource_id':resource,
                'positions':list(positions),'expected_token':expected_token,'previous':before,
                'source':'local_model','physical_observation':False}
            ledger.setdefault('tip_load_events',[]).append(event)
            ledger.setdefault('tip_loads',{})[resource]={'load_id':request_id,'positions':list(positions)}
            state=ledger['state']
            state['available_tips']=[p for p in state['available_tips'] if not p.startswith(prefix)]+[prefix+p for p in positions]
            state['used_tips']=[p for p in state['used_tips'] if not p.startswith(prefix)]
            state['revision']+=1
            self.model.repository.save(ledger)
            return deepcopy(event)


class HamiltonLocalMagneticDecodeInteractor:
    """Decode explicit local commands and native transfer artifacts, never OS predictions."""
    def decode(self, artifacts, profile):
        from dataclasses import replace
        from ..models import MethodArtifact
        # A composite contains independently validated native sub-bundles. Keep
        # their 128-file limit; allow a bounded 2048-file composite envelope.
        decoder=HamiltonMethodDecodeInteractor();files=decoder.artifacts(artifacts,max_files=2048)
        try:value=json.loads(files['magnetic_local_generated.json'])
        except (ValueError,KeyError) as error:raise SimulationError('HAM_LOCAL_MAGNETIC_BUNDLE_INVALID') from error
        if (profile.magnetic is None or not isinstance(value,dict)
                or set(value)!={'schema','local_model_only','completion_unit','commands'}
                or value['schema']!='culsma_hamilton_local_magnetic_v1' or value['local_model_only'] is not True
                or value['completion_unit'] not in ('batch','operation') or not isinstance(value['commands'],list)
                or not 1<=len(value['commands'])<=1000):
            raise SimulationError('HAM_LOCAL_MAGNETIC_BUNDLE_INVALID')
        actions=[];used={'magnetic_local_generated.json'};prefixes=set();positions=set()
        for ordinal,command in enumerate(value['commands']):
            if not isinstance(command,dict):raise SimulationError('HAM_LOCAL_MAGNETIC_BUNDLE_INVALID')
            kind=command.get('kind')
            if kind=='transfer':
                if (set(command)!={'kind','prefix','entrypoint','producer'}
                        or not isinstance(command['prefix'],str) or re.fullmatch(r'transfer_[0-9]+/',command['prefix']) is None
                        or command['prefix'] in prefixes or command['entrypoint']!='transfer_generated.hsl'
                        or command['producer'] is not None and not isinstance(command['producer'],str)):
                    raise SimulationError('HAM_LOCAL_MAGNETIC_BUNDLE_INVALID')
                prefix=command['prefix'];prefixes.add(prefix)
                subset=tuple(MethodArtifact(name[len(prefix):],'application/octet-stream',content,sha256(content).hexdigest())
                             for name,content in files.items() if name.startswith(prefix))
                native=decoder.decode(subset,command['entrypoint'],profile)
                used.update(prefix+name for name,_ in native.files);positions.update(native.layout_positions)
                producer=command['producer']
                if producer is not None:
                    sources = {a.location for a in native.actions if a.kind == 'aspirate'}
                    destinations = {a.location for a in native.actions if a.kind == 'dispense'}
                    if (not sources or any(loc.split('/')[0] not in (profile.magnetic.labwares or (profile.magnetic.labware,)) for loc in sources)
                            or sources & destinations):
                        raise SimulationError('HAM_LOCAL_MAGNETIC_FLOWTHROUGH_INVALID')
                actions.extend(replace(a, parameters=(*a.parameters, ('magnetic_producer', producer)))
                               if a.kind in ('aspirate', 'dispense') and producer is not None else a
                               for a in native.actions)
                if producer is not None:
                    actions.insert(len(actions)-len(native.actions),DecodedAction('magnetic_require','RequireField',ordinal,
                        next(iter(sources)).split('/')[0],parameters=(('producer',producer),('module_id',profile.magnetic.module_id))))
            elif kind in ('magnetic_dock','magnetic_wait','magnetic_remove'):
                expected={'kind','labware','module_id','producer'}|({'seconds'} if kind=='magnetic_wait' else set())
                if (set(command)!=expected or command['labware'] not in (profile.magnetic.labwares or (profile.magnetic.labware,))
                        or command['module_id']!=profile.magnetic.module_id or not isinstance(command['producer'],str)
                        or not command['producer']):raise SimulationError('HAM_LOCAL_MAGNETIC_BUNDLE_INVALID')
                if kind=='magnetic_wait':
                    seconds=command['seconds']
                    if type(seconds) not in (int,float) or not Decimal(str(seconds)).is_finite() or not 0<seconds<=3600:
                        raise SimulationError('HAM_LOCAL_MAGNETIC_WAIT_INVALID')
                parameters=tuple((k,str(command[k])) for k in ('module_id','producer','seconds') if k in command)
                actions.append(DecodedAction(kind,kind,ordinal,command['labware'],parameters=parameters))
            else:raise SimulationError('HAM_LOCAL_MAGNETIC_BUNDLE_INVALID')
        if used!=set(files):raise SimulationError('HAM_LOCAL_MAGNETIC_EXTRA_ARTIFACT')
        # Batch completion means all retained conditions have been explicitly removed.
        if value['completion_unit']=='batch':actions.append(DecodedAction('magnetic_closed','VerifyNoRetainedField',len(actions)))
        digests=tuple(sorted((name,sha256(content).hexdigest()) for name,content in files.items()))
        digest=sha256(json.dumps(digests,separators=(',',':')).encode()).hexdigest()
        return DecodedMethod('magnetic_local_generated.json',digest,digests,tuple(actions),frozenset(positions),value['completion_unit'])


class HamiltonMagneticSimulationInteractor:
    def apply(self, action, state, profile):
        s=profile.magnetic;values=dict(action.parameters)
        if s is None:raise SimulationError('HAM_LOCAL_MAGNETIC_PROFILE_REQUIRED')
        if state.tip_attached or Decimal(state.channel_volume_uL):raise SimulationError('HAM_LOCAL_MAGNETIC_CHANNEL_UNSAFE')
        if action.kind=='magnetic_closed':
            if state.magnetic_producer is not None or any(v == 'module:' + s.module_id for v in state.plate_locations.values()):
                raise SimulationError('HAM_LOCAL_MAGNETIC_RELEASE_MISSING')
        else:
            if action.location not in (s.labwares or (s.labware,)) or values.get('module_id')!=s.module_id:
                raise SimulationError('HAM_LOCAL_MAGNETIC_LOCATION_INVALID')
            producer=values['producer'];plate=action.location;location=state.plate_locations.get(plate)
            if action.kind=='magnetic_dock':
                if state.magnetic_producer is not None or location!='deck:'+plate:
                    raise SimulationError('HAM_LOCAL_MAGNETIC_ALREADY_RETAINED')
                state.plate_locations[plate]='module:'+s.module_id
                state.magnetic_producer=producer;state.magnetic_waited=False
            else:
                if state.magnetic_producer!=producer or location!='module:'+s.module_id:
                    raise SimulationError('HAM_LOCAL_MAGNETIC_PRODUCER_MISMATCH')
                if action.kind=='magnetic_wait':
                    if state.magnetic_waited:raise SimulationError('HAM_LOCAL_MAGNETIC_ALREADY_WAITED')
                    state.virtual_time_seconds=str(Decimal(state.virtual_time_seconds)+Decimal(values['seconds']))
                    state.magnetic_waited=True
                elif action.kind=='magnetic_require':
                    if not state.magnetic_waited:raise SimulationError('HAM_LOCAL_MAGNETIC_NOT_READY')
                elif action.kind=='magnetic_remove':
                    if not state.magnetic_waited:raise SimulationError('HAM_LOCAL_MAGNETIC_NOT_READY')
                    state.plate_locations[plate]='deck:'+plate
                    state.magnetic_producer=None;state.magnetic_waited=False
                else:raise SimulationError('HAM_LOCAL_MAGNETIC_ACTION_UNSUPPORTED')
        state.revision+=1
        return {'kind':action.kind,'function':action.function,'line':action.line,'location':action.location,
                'parameters':values,'status':'returned','revision':state.revision,'source':'local_model_only'}


class HamiltonLocalSimulationProfileInteractor:
    """Choose an explicitly installed independent inventory, never a remote fallback."""
    def select(self, configuration, loadout, workspace, magnetic_loadout=None):
        from pathlib import Path
        if configuration.get('processing', {}).get('magnet') is None or magnetic_loadout is None:
            return Path(loadout), Path(workspace)
        path = Path(magnetic_loadout)
        if not path.is_file() or path.is_symlink():
            raise SimulationError('HAM_LOCAL_MAGNETIC_LOADOUT_REQUIRED')
        return path, Path(workspace) / 'magnetic'
