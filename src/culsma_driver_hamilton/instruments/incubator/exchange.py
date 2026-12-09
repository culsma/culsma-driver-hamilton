"""Emit pinned or validated imported-plate Cytomat simulation routes.

The native transport library owns its Get/Place records. Imported endpoints
require separate native validation; this module never supplies vendor library code.
"""
from hashlib import sha256
import zlib
import re
from culsma_driver_hamilton.instruments.plate_transport.exchange_library import INCLUDE, exchange_library
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string

from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.instruments.incubator.method import HamiltonCytomatMethodInteractor
from culsma_driver_hamilton.instruments.plate_transport.method import HamiltonTransportMethodInteractor
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor


INSTANCE_EXCHANGE_PROFILE = 'c5_native_instance_exchange_v1'
EXCHANGE_PROFILE = 'c5_native_exchange_d1_cy_20261104'
EXCHANGE_PROFILE_24 = 'c5_native_exchange_corning24_t40_20261104'
EXCHANGE_LAYOUT_BODIES = {
    EXCHANGE_PROFILE:'832d1fd90e293253b232c445f01f21d9dfa430eaea6cb34915384e57b478f58e',
    EXCHANGE_PROFILE_24:'aac0bc9f9baf39bfe636028c20c5d2a55d341aefd74cd5b74648c39c1b3dc547',
}


class HamiltonCytomatExchangeMethodInteractor:
    layout_body_sha256 = '832d1fd90e293253b232c445f01f21d9dfa430eaea6cb34915384e57b478f58e'

    def validate_layout(self, content, transport_profile=EXCHANGE_PROFILE, home="DWP96_D1", *, mode="simulation", port=1):
        if transport_profile == INSTANCE_EXCHANGE_PROFILE:
            archive = HamiltonNativeArchiveInteractor()
            archive.validate_checksum(content)
            section, _ = archive.read_section(content, 8)
            fields = dict(section.fields)
            rows = {fields[f"Labware.{i}.Id"]: {k[len(f"Labware.{i}."):]: v for k, v in fields.items() if k.startswith(f"Labware.{i}.")}
                    for i in range(1, int(fields["Labware.Cnt"]) + 1)}
            if (not isinstance(home, str) or not home
                    or any(name not in rows or rows[name]["File"].replace("\\", "/").split("/")[-1] != "ABg_96_VB_DWP_2200ul.rck"
                           or rows[name]["Angle"] != "0" for name in (home, "DWP96_CY"))):
                raise MethodPreparationError("HAM_CYTOMAT_EXCHANGE_LAYOUT_UNSUPPORTED", "Native ABgene home and Cytomat exchange endpoints required")
            return
        HamiltonNativeArchiveInteractor().validate_checksum(content)
        boundary = content.rfind(b'\r\n* $$author=')
        if (transport_profile not in EXCHANGE_LAYOUT_BODIES
                or sha256(content[:boundary]).hexdigest() != EXCHANGE_LAYOUT_BODIES[transport_profile]):
            raise MethodPreparationError('HAM_CYTOMAT_EXCHANGE_LAYOUT_UNSUPPORTED',
                'The reviewed D1/CY instance layout is required; other routes need commissioning')

    def insert_once(self, text, marker, insertion):
        if text.count(marker) != 1:
            raise MethodPreparationError('HAM_CYTOMAT_CANDIDATE_TEMPLATE_CHANGED', marker)
        return text.replace(marker, insertion + '\r\n' + marker, 1)

    def prepare(self, layout_content, temperature, seconds, environment, transport_profile=EXCHANGE_PROFILE, home="DWP96_D1", *, mode="simulation", port=1, stacker=1, level=1):
        self.validate_layout(layout_content,transport_profile,home)
        source = HamiltonCytomatMethodInteractor().source(temperature, seconds, port, stacker, level, environment, mode=mode).decode('ascii').split('// $$author=')[0]
        source = ('global device ML_STAR ("layout_generated.lay", "ML_STAR", hslTrue);\r\n'
            + INCLUDE + '\r\n' + source)
        initialize = next(row for row in HamiltonTransportMethodInteractor().profile()['records'] if row['phase'] == 'INITIALIZE')
        source = self.insert_once(source, '  phase="INITIALIZE";', '\r\n'.join([
            '  TRANSPORTCONTROLLER::_InitLibrary();',
            '  Trace("[CULSMA_CY_EXCHANGE] phase=ROBOT_INITIALIZE state=requested");',
            f'  stepResults=ML_STAR._{initialize["command"]}("{initialize["guid"]}");',
            '  Trace("[CULSMA_CY_EXCHANGE] phase=ROBOT_INITIALIZE state=returned");']))
        source = source.replace('timer holdTimer;', 'timer holdTimer;\r\nvariable stepResults[];')
        source = self.insert_once(source, '  phase="STORE";', '\r\n'.join([
            '  phase="MOVE_TO_EXCHANGE";',
            '  Trace("[CULSMA_CY_EXCHANGE] phase=MOVE_TO_EXCHANGE state=requested");',
            f'  TRANSPORTCONTROLLER::IPG_DeckToCytomat(ML_STAR,{hsl_string(home)});',
            '  Trace("[CULSMA_CY_EXCHANGE] phase=MOVE_TO_EXCHANGE state=returned");']))
        source = self.insert_once(source, '  phase="TERMINATE";', '\r\n'.join([
            '  phase="MOVE_FROM_EXCHANGE";',
            '  Trace("[CULSMA_CY_EXCHANGE] phase=MOVE_FROM_EXCHANGE state=requested");',
            f'  TRANSPORTCONTROLLER::IPG_CytomatToDeck(ML_STAR,{hsl_string(home)});',
            '  Trace("[CULSMA_CY_EXCHANGE] phase=MOVE_FROM_EXCHANGE state=returned");',
            '  TRANSPORTCONTROLLER::IPG_Park(ML_STAR);',
            '  TRANSPORTCONTROLLER::_ExitLibrary();']))
        hsl = make_hsl_artifact('cytomat_exchange_generated.hsl', source.splitlines(), generation_time='2026-11-04 00:00')
        # The method owns its initialization record. Vendor Get/Put records stay
        # in the installed transport library and are never rewritten here.
        text = 'HxCfgFile,3;\r\n\r\nConfigIsValid,Y;\r\n\r\n' + initialize['record'].replace('\r\n', '\n').replace('\n', '\r\n') + '\r\n'
        raw = text.encode('ascii')
        prefix = b'* $$author=Culsma$$valid=0$$time=2026-11-04 00:00$$checksum='
        footer = prefix + f'{zlib.crc32(raw+prefix):08x}'.encode() + b'$$length=000$$'
        stp = raw + footer.replace(b'length=000', f'length={len(footer)+2:03d}'.encode())
        artifacts = {hsl.name: hsl.content, 'cytomat_exchange_generated.stp': stp, 'layout_generated.lay': layout_content}
        artifacts.update((a.name, a.content) for a in exchange_library(cytomat=True, simulated=mode == 'simulation'))
        return artifacts, {'transport_profile': transport_profile,
            'home': home, 'exchange': 'DWP96_CY',
            'native_records_owner': 'culsma_sdk_transport_library',
            'transport_simulated': mode == 'simulation', 'physical_transport': mode == 'physical',
            'vendor_validation': 'not_performed',
            'initialization_record_sha256': sha256(initialize['record'].encode()).hexdigest()}
