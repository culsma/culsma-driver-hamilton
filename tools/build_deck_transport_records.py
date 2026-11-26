"""Build native transport steps from MIT SDK controllers and Culsma route parameters."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from tools.import_sdk_station import COMMIT, native_record_text, sdk_record

DIRECTORY = Path(__file__).resolve().parents[1] / 'src/culsma_driver_hamilton/templates/hig_transport'
CONTROLLERS = {
    'iSWAP': '20c8d3d3928883cc298d1540e50b67acbc00858c63ad9a3646af90984f4f327d',
    'Firmware': 'f319744d7477903a28666a62e32d8fa32381286537281ec9c025930921c1ea30',
}
# SDK record, native method interface and controller.
ACTIONS = {
    'Initialize': ('f29578c9_e9d7_48bf_b5a977c86d4cc943', '1C0C0CB0_7C87_11D3_AD83_0004ACB1DCB2', 'iSWAP'),
    'ParkISwap': ('d66fc793_1c11_4056_bc066dfeceb2f4f8', '86F668D0_478C_41b6_A78B_8B6B8EAA54A7', 'iSWAP'),
    'GetPlate': ('166b6700_1627_4218_9f12918b728bacca', 'CC819D7A_5DD8_4d13_A921_D74A06460F9E', 'iSWAP'),
    'PutPlate': ('a24cf808_c76a_4730_b94570a06eed617f', 'E34155E5_7529_4b6b_AE3E_CDDA40789D55', 'iSWAP'),
    'FirmwareCommand': ('76712e2d_0d71_4b91_87dd7c2f7749fe02', '1FB5DA01_3ACB_11d4_AE1F_0004ACB1DCB2', 'Firmware'),
}
# Stable method-local IDs are part of the trace contract.
HIG = (
    ('INITIALIZE', 'Initialize'), ('PARK_BEFORE_HIG_HOME', 'ParkISwap'),
    ('SLOW_OUT_P', 'A1R0PSwv25000wr500tv8000tr500'), ('SLOW_OUT_Y', 'A1R0YSyv50000'),
    ('GET_E4', 'GetPlate'), ('M5_APPROACH_CE_Y', 'A1R0YAya140000'),
    ('M5_APPROACH_CE_POSITION', 'A1R0PDpd23'), ('PUT_CE_BUCKET0', 'PutPlate'),
    ('RESTORE_OUT_P', 'A1R0PSwv35000wr100000tv35000tr100000'), ('RESTORE_OUT_Y', 'A1R0YSyv50000'),
    ('PARK_AFTER_PUT_CE', 'ParkISwap'),
    ('SLOW_RETURN_P', 'A1R0PSwv35000wr100000tv35000tr100000'), ('SLOW_RETURN_Y', 'A1R0YSyv50000'),
    ('GET_CE_BUCKET0', 'GetPlate'), ('M5_RETURN_CE_Y', 'A1R0YAya140000'),
    ('M5_RETURN_CE_POSITION', 'A1R0PDpd43'), ('PUT_E4', 'PutPlate'),
    ('RESTORE_RETURN_P', 'A1R0PSwv70000wr275000tv75000tr205000'), ('RESTORE_RETURN_Y', 'A1R0YSyv50000'),
    ('PARK_FINAL', 'ParkISwap'),
)
DECK = (('GET_DECK_SHORT', 'GetPlate'), ('PUT_DECK', 'PutPlate'))


def bind_record(tokens, names, constants, field_values):
    """Update HxPars scalar encodings and their reverse variable-use index together."""
    result = []
    i = 0
    while i < len(tokens):
        key = tokens[i]
        i += 1
        if key.startswith('(') and key[1:] in constants:
            depth = 1
            while depth:
                token = tokens[i]
                depth += int(token.startswith('(')) - int(token == ')')
                i += 1
        elif key.startswith('('):
            result.append('(' + names.get(key[1:], key[1:]))
        elif key == ')':
            result.append(key)
        else:
            value = tokens[i]
            i += 1
            if value in constants:
                field_type, value = constants[value]
                key = field_type + key[1:]
            else:
                value = field_values.get(key, names.get(value, value))
            result.extend([key[:1] + names.get(key[1:], key[1:]), value])
    return result


def transport_record(archives, phase, operation, guid, short):
    kind = 'FirmwareCommand' if operation.startswith('A1R0') else operation
    source, command, controller = ACTIONS[kind]
    tokens = sdk_record(archives[controller], source)
    names = {}
    constants = {}
    values = {'1CommandStepFileGuid': guid}
    if kind in ('GetPlate', 'PutPlate'):
        cytomat = phase in ('GET_CY', 'PUT_CY')
        hotel = cytomat or phase in ('GET_CE_BUCKET0', 'PUT_CE_BUCKET0')
        picking = kind == 'GetPlate'
        names['l_seqTemp'] = (('culsmaDeckSource' if short else 'l_seqSource') if picking
                              else ('culsmaDeckTarget' if short else 'l_seqTarget'))
        constants.update(l_intOrientation=('3', '2' if cytomat else '3' if hotel else '1'),
                         l_intGripDirection=('3', '0' if short else '1'),
                         l_intGripInverse=('3', '0' if hotel and not cytomat else '1'),
                         l_fltTolerance=('5', '2'), l_intGripForce=('3', '5'))
        values.update({'3GripperHotel': str(int(hotel)), '5-534183773': '2',
                       '3': '8' if picking else '9', '3l_seqTemp': '6' if picking else '7'})
        if cytomat:
            constants.update(l_fltLiftHeight=('5', '10'), l_fltRetractDistance=('5', '200'))
        elif hotel:
            names.update(l_fltLiftHeight='i_intIPGLiftUpHeightCentrifuge',
                         l_fltRetractDistance='i_intIPGRetractDistanceCentrifuge')
        else:
            constants.update(l_fltLiftHeight=('5', '0'), l_fltRetractDistance=('5', '0'))
        names.update(l_fltGripOpen='culsmaDeckOpenWidth' if short else 'l_fltOpenWidth',
                     l_fltGripWidth='culsmaDeckGripWidth' if short else 'l_fltGripWidth',
                     l_fltGripHeight='culsmaDeckGripHeight' if short else 'l_fltGripHeight')
    elif kind == 'FirmwareCommand':
        constants['l_strCommandString'] = ('1', '"' + operation + '"')
    if kind in ('Initialize', 'GetPlate', 'PutPlate'):
        values['3UseDefault'] = '1'
    tokens = bind_record(tokens, names, constants, values)
    return {'phase': phase, 'kind': kind, 'command': command, 'guid': guid,
            'sdk_controller': controller, 'source_guid': source,
            'record': native_record_text(guid, tokens)}


def build(checkout, target):
    archives = {}
    for controller, digest in CONTROLLERS.items():
        archive = (checkout / 'sdk_method_structure/Library/Controllers' /
                   (controller + 'Controller.stp')).read_bytes()
        if sha256(archive).hexdigest() != digest:
            raise ValueError('Unexpected SDK controller ' + controller)
        archives[controller] = archive
    for filename, phases, prefix in [('deck_records.json', DECK, '17110001'),
                                     ('records.json', HIG, '33030301'),
                                     ('cytomat_records.json', (('GET_CY', 'GetPlate'), ('PUT_CY', 'PutPlate')), '26110001')]:
        rows = [transport_record(archives, phase, operation,
                                 f'{prefix}_1000_4000_800000000000{i:04}', filename != 'records.json')
                for i, (phase, operation) in enumerate(phases, 1)]
        payload = {'sdk_commit': COMMIT, 'license': 'MIT', 'controllers': CONTROLLERS, 'records': rows}
        (target / filename).write_text(json.dumps(payload, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sdk_checkout', type=Path)
    build(parser.parse_args().sdk_checkout, DIRECTORY)
