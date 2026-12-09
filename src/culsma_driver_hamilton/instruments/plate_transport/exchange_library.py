"""Compile the commissioned robot handoffs as a method-relative VENUS library."""
from hashlib import sha256
from importlib.resources import files
import json

from culsma_driver_hamilton.operations.sdk_notice import sdk_notice
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.instruments.plate_transport.deck_method import HamiltonDeckTransportMethodInteractor
from culsma_driver_hamilton.instruments.plate_transport.method import HamiltonTransportMethodInteractor
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor

LIBRARY = 'transport_sdk/Exchange'
INCLUDE = f'#include "{LIBRARY}.hsl"'
CY_DIGEST = '92ac4ac9ad5d72b914d46b2916428799cbdf0a7db14ad395174543103e6cfefc'


def handoff_function(name, endpoint, outbound, declarations, sequences, phases, records):
    src, dst = sequences
    source, target = ('home', f'"{endpoint}"') if outbound else (f'"{endpoint}"', 'home')
    return [f'function {name}(device & ML_STAR, string home) void {{',
            'variable result[];', f'sequence {src}; sequence {dst};', declarations,
            f'if(!DevIsValidLabwareForCurrentDeckLayout(ML_STAR,{source}) || '
            f'!DevIsValidLabwareForCurrentDeckLayout(ML_STAR,{target})) {{ abort; }}',
            f'DevGetSequence(ML_STAR,{source},{src}); DevGetSequence(ML_STAR,{target},{dst});',
            f'if({src}.GetTotal()<1 || {dst}.GetTotal()<1) {{ abort; }}',
            *(f'result=ML_STAR._{records[p]["command"]}("{records[p]["guid"]}");' for p in phases),
            '}']


def exchange_library(*, cytomat=False, centrifuge=False, simulated=True):
    motion = HamiltonTransportMethodInteractor()
    records = {r['phase']: r for r in motion.profile()['records']}
    lines = [*sdk_notice(), '#include "HSLDevLib.hsl"', 'namespace TRANSPORTCONTROLLER {',
             'function _InitLibrary() void { }', 'function _ExitLibrary() void { }',
             'function IPG_Park(device & ML_STAR) void { variable result[];',
             f'result=ML_STAR._{records["PARK_FINAL"]["command"]}("{records["PARK_FINAL"]["guid"]}"); }}']
    used = ['PARK_FINAL']
    if cytomat:
        deck = HamiltonDeckTransportMethodInteractor()
        records.update(deck.records())
        raw = files('culsma_driver_hamilton').joinpath('templates/hig_transport/cytomat_records.json').read_bytes()
        if sha256(raw).hexdigest() != CY_DIGEST:
            raise MethodPreparationError('HAM_MOTION_PROFILE_CHANGED', 'Cytomat exchange')
        records.update((r['phase'], r) for r in json.loads(raw)['records'])
        for outbound, name, phases in [(True, 'IPG_DeckToCytomat', ['GET_DECK_SHORT', 'PUT_CY']),
                                       (False, 'IPG_CytomatToDeck', ['GET_CY', 'PUT_DECK'])]:
            lines.extend(handoff_function(name, 'DWP96_CY', outbound, deck.grip_declaration(),
                                          ('culsmaDeckSource', 'culsmaDeckTarget'), phases, records))
            used.extend(phases)
    if centrifuge:
        declarations = (motion.long_grip_declaration() +
                        ' variable i_intIPGLiftUpHeightCentrifuge(5),i_intIPGRetractDistanceCentrifuge(300);')
        for outbound, name, phases in [
                (True, 'IPG_DeckToCentrifuge', ['GET_E4', 'M5_APPROACH_CE_Y', 'M5_APPROACH_CE_POSITION', 'PUT_CE_BUCKET0']),
                (False, 'IPG_CentrifugeToDeck', ['GET_CE_BUCKET0', 'M5_RETURN_CE_Y', 'M5_RETURN_CE_POSITION', 'PUT_E4'])]:
            phases = [phase for phase in phases if not simulated or records[phase]['kind'] != 'FirmwareCommand']
            lines.extend(handoff_function(name, 'DWP96_CE', outbound, declarations,
                                          ('l_seqSource', 'l_seqTarget'), phases, records))
            used.extend(phases)
    hsl = make_hsl_artifact(LIBRARY + '.hsl', [*lines, '}'])
    body = 'HxCfgFile,3;\r\n\r\nConfigIsValid,Y;\r\n\r\n' + '\r\n\r\n'.join(records[k]['record'] for k in used)
    content = HamiltonNativeArchiveInteractor().wrap((body + '\r\n').encode('ascii'))
    return hsl, MethodArtifact(LIBRARY + '.stp', 'application/octet-stream', content, sha256(content).hexdigest())
