"""Emit IPG/HiG vendor methods from pinned native step records."""
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
from hashlib import sha256
import json
from culsma_driver_hamilton.operations.sdk_notice import sdk_notice
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.hardware_profile_models import HamiltonGripSide
from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.repositories.motion import BundledHamiltonTransportRepository


class HamiltonTransportMethodInteractor:
    profile_sha256 = '43cc7dcf103cbad043373c8b2f33539ebdb5b08400fe600c36c429947c6e3b24'
    legacy_profile_sha256 = '7a2b4a037358f1b6c5f4f64f24e51000a23a154cda0ab55b67ea063176f2c26e'

    def __init__(self, repository=None):
        self.repository = repository or BundledHamiltonTransportRepository()

    def profile(self):
        raw = self.repository.read()
        if sha256(raw).hexdigest() != self.profile_sha256:
            raise MethodPreparationError('HAM_MOTION_PROFILE_CHANGED', 'Review the pinned native transport records')
        return json.loads(raw)

    @classmethod
    def long_grip_declaration(cls):
        profiles = FileHamiltonHardwareProfileRepository()
        grip = profiles.read(profiles.handling('ABg_96_VB_DWP_2200ul', 'iswap', HamiltonGripSide.LONG, 0))
        if grip['native_records_sha256'] not in (cls.profile_sha256, cls.legacy_profile_sha256):
            raise MethodPreparationError('HAM_MOTION_PROFILE_CHANGED', grip['id'])
        return (f'variable l_fltGripWidth({grip["width_mm"]}), '
                f'l_fltOpenWidth({grip["open_width_mm"]}), l_fltGripHeight({grip["grip_height_mm"]});')

    def emit(self, intent, layout, *, mode='simulation', adapter_id='0'):
        execution = HamiltonExecutionContext(mode)
        profile = self.profile()
        outbound = intent.destination.startswith('module:')
        names = (('SLOW_OUT_P', 'SLOW_OUT_Y', 'GET_E4', 'M5_APPROACH_CE_Y',
                  'M5_APPROACH_CE_POSITION', 'PUT_CE_BUCKET0', 'RESTORE_OUT_P', 'RESTORE_OUT_Y', 'PARK_AFTER_PUT_CE')
                 if outbound else ('SLOW_RETURN_P', 'SLOW_RETURN_Y', 'GET_CE_BUCKET0', 'M5_RETURN_CE_Y',
                  'M5_RETURN_CE_POSITION', 'PUT_E4', 'RESTORE_RETURN_P', 'RESTORE_RETURN_Y', 'PARK_FINAL'))
        records = {r['phase']: r for r in profile['records']}
        phases = ('INITIALIZE', 'PARK_BEFORE_HIG_HOME') + names
        source, target = ((intent.labware, 'culsma_hig_bucket0') if outbound
                          else ('culsma_hig_bucket0', intent.labware))
        first, last = ('A1', 'H12') if outbound else ('H12', 'A1')
        lines = [('// Simulation candidate only; native firmware movement is deliberately skipped.' if execution.simulated
                  else '// Hardware transport; native firmware steps are included.'),
            'global device ML_STAR ("layout_generated.lay", "ML_STAR", hslTrue);',
            '#include "BioNex HiG\\\\HSLHiGCentrifugeLib.hsl"',
            '#include "HSLDevLib.hsl"',
            'sequence l_seqSource;', 'sequence l_seqTarget;', 'sequence deckPlate;',
            'variable stepResults[];', 'variable i_blnInverseGrip(hslTrue);',
            self.long_grip_declaration(),
            'variable i_intIPGLiftUpHeightCentrifuge(5), i_intIPGRetractDistanceCentrifuge(300);',
            'variable result(0), spinning(-2), nativeError(0);', 'string firmware;',
            'namespace _Method {',
            'function Check(string phase, variable code) void {',
            ' Trace("[CULSMA_MOTION_SIM] phase=",phase," return_code=",code);',
            ' if(code!=0) { Trace("[CULSMA] BODY_ERROR phase=",phase); abort; }', '}',
            'function Stopped() void { spinning=-2;',
            ' result=HSLHiGCentrifugeLib::IsSpinning(spinning); Check("IS_SPINNING",result);',
            ' if(spinning!=0) { Trace("[CULSMA] BODY_ERROR ROTOR_NOT_STOPPED"); abort; }', '}',
            'function OffsetDeck(variable delta) void {',
            ' object deck; object plate; object edit;',
            ' deck=ML_STAR.GetDeckLayoutObject();',
            f' plate=deck.Labware("{intent.labware}");',
            ' plate.GetObject2("{39A3639F-97AB-444D-86D3-253122BD2202}",edit);',
            ' if(edit.IsNull()) { Trace("[CULSMA] BODY_ERROR E4_LAYOUT_UNRESOLVED"); abort; }',
            ' edit.MoveDelta(0,0,delta);', '}',
            'method main() void {', ' onerror goto FAILED;',
            ' ' + execution.guard('SIMULATION_REQUIRED'),
            f' Trace("[CULSMA_MOTION_SIM] MODE_GUARD venus_simulation={int(execution.simulated)} hardware_simulation={int(execution.simulated)}");',
            ' result=HSLHiGCentrifugeLib::OverrideSimulation(hslFalse); Check("WRAPPER_DISPATCH",result);',
            f' result={execution.hig_connection(adapter_id)}; Check("CONNECT",result);',
            ' Stopped();',
            f' l_seqSource.Add("{source}","{first}"); l_seqTarget.Add("{target}","{last}");',
            ' l_seqSource.SetCurrentPosition(1); l_seqSource.SetMax(1);',
            ' l_seqTarget.SetCurrentPosition(1); l_seqTarget.SetMax(1);', ' OffsetDeck(-5);']
        for name in phases:
            if name == names[0]:
                # Never home with a plate already inside the rotor on the return path.
                if outbound:
                    lines += [' Stopped(); result=HSLHiGCentrifugeLib::Home(); Check("HOME_EMPTY",result);']
                lines += [' Stopped(); result=HSLHiGCentrifugeLib::CloseShield(); Check("CLOSE_BEFORE_OPEN",result);',
                    ' Stopped(); result=HSLHiGCentrifugeLib::OpenShield(0); Check("OPEN_BUCKET_0",result);']
            record = records[name]
            if execution.simulated and record['kind'] == 'FirmwareCommand':
                lines += [f' Trace("[CULSMA_MOTION_SIM] phase={name} skipped_native_firmware_in_simulation=1");']
                continue
            lines += [f' Trace("[CULSMA_MOTION_SIM] phase={name} state=requested");',
                f' stepResults=ML_STAR._{record["command"]}("{record["guid"]}");',
                f' Trace("[CULSMA_MOTION_SIM] phase={name} state=returned");']
        lines += [' OffsetDeck(5);',
            ' Stopped(); result=HSLHiGCentrifugeLib::CloseShield(); Check("CLOSE_AFTER_MOVE",result);',
            ' result=HSLHiGCentrifugeLib::Disconnect(); Check("DISCONNECT",result);',
            ' Trace("[CULSMA] BODY_RETURNED;"); return;', 'FAILED: {}',
            ' nativeError=err.GetId(); onerror goto 0;',
            ' Trace("[CULSMA] BODY_ERROR native_error=",nativeError); abort;', '}', '}']
        hsl = make_hsl_artifact('labware_move_generated.hsl', sdk_notice() + lines, generation_time='2026-10-23 00:00')
        chosen = [records[name]['record'] for name in phases if not execution.simulated or records[name]['kind'] != 'FirmwareCommand']
        body = ('HxCfgFile,3;\r\n\r\nConfigIsValid,Y;\r\n\r\n'+'\r\n\r\n'.join(chosen)).replace('\r\n','\n')
        # STP uses the native '*' checksum footer, not the HSL comment marker.
        import zlib
        content = ('\r\n'.join(body.splitlines())+'\r\n').encode()
        prefix = b'* $$author=Culsma$$valid=0$$time=2026-10-23 00:00$$checksum='
        footer = prefix + f'{zlib.crc32(content+prefix):08x}'.encode() + b'$$length=000$$'
        raw = content + footer.replace(b'length=000', f'length={len(footer)+2:03d}'.encode())
        stp = MethodArtifact('labware_move_generated.stp', 'application/octet-stream', raw, sha256(raw).hexdigest())
        return hsl, stp, next(a for a in layout.artifacts if a.name == 'layout_generated.lay')
