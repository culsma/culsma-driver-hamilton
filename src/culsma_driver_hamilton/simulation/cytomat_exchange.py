"""Bounded model of the D1/CY route observed in official VENUS simulation.

The installed transport library is represented by its observed Get/Place contract,
not interpreted as firmware. Only the reviewed native layout and method structure
are accepted. Environment/dwell values remain inputs, never measured outcomes.
"""
from decimal import Decimal
from dataclasses import replace
from hashlib import sha256
import json
import re

from .models import DecodedAction, DecodedMethod, SimulationError
from ..interactors.native_archive_interactor import HamiltonNativeArchiveInteractor


INSTANCE_EXCHANGE_PROFILE = 'c5_native_instance_exchange_v1'
EXCHANGE_PROFILE = 'c5_native_exchange_d1_cy_20261104'
# Independently retained from the two official native traces. Do not import the
# emitter's allowlist: the model must reject a newly emitted, unreviewed route.
EXCHANGE_PROFILE_24 = 'c5_native_exchange_corning24_t40_20261104'
EXCHANGE_LAYOUT_BODIES = {
    EXCHANGE_PROFILE:'832d1fd90e293253b232c445f01f21d9dfa430eaea6cb34915384e57b478f58e',
    EXCHANGE_PROFILE_24:'aac0bc9f9baf39bfe636028c20c5d2a55d341aefd74cd5b74648c39c1b3dc547',
}


class HamiltonCytomatExchangeDecodeInteractor:
    layout_sha256 = 'd19b13bfe9e8da6a81208c1f7908e65f1029c7a59bcf18d1248e00f84cb2b626'
    # Independently retained native body identity permits a fresh audit footer,
    # without consulting emitter predictions or accepting changed layout fields.
    layout_body_sha256 = '832d1fd90e293253b232c445f01f21d9dfa430eaea6cb34915384e57b478f58e'
    initialization_sha256 = 'a99c207a82b26647b34103dbd1eedb1f1d3bfed35f1746970746d800ed8591e9'
    sdk_initialization_sha256 = 'ac9ec7f5d8ec4f01da62b1389105f4f835d244028e99c49e16accbb1e1d1fffc'
    exchange_hashes = {
        'transport_sdk/Exchange.hsl': '8a876f15939a5a149ff552f87f0d477721659a571fd730ae632efd89fb9cc147',
        'transport_sdk/Exchange.stp': '2c311872f3694cc6ad60d60a14ce519a9373b4f3865dd967d52109d5bb1608ce',
    }
    # All executable lines, including guards, error paths and library lifecycle,
    # are pinned after substituting only parsed environment/duration arguments.
    structure_sha256 = '009bb7525cb2b5cdb4b56a0fa99416530fe856aef7d73d4c6b09bbf574ed593c'

    def validate_dependencies(self, files, profile, step_file='cytomat_exchange_generated.stp'):
        if (profile.cytomat is None or profile.cytomat.profile_id not in (*EXCHANGE_LAYOUT_BODIES, INSTANCE_EXCHANGE_PROFILE)):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_PROFILE_REQUIRED')
        entrypoint = step_file[:-4] + '.hsl'
        sdk = b'#include "transport_sdk/Exchange.hsl"' in files[entrypoint]
        helpers = {name: sha256(value).hexdigest() for name, value in files.items()
                   if name.startswith('transport_sdk/')}
        if helpers != (self.exchange_hashes if sdk else {}):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_LAYOUT_OR_STEPS_CHANGED')
        expected_init = self.sdk_initialization_sha256 if sdk else self.initialization_sha256
        raw = files['layout_generated.lay']
        HamiltonNativeArchiveInteractor().validate_checksum(raw)
        if profile.cytomat.profile_id == INSTANCE_EXCHANGE_PROFILE:
            self.validate_instance_layout(raw, profile.cytomat)
            layout_matches = True
        else:
            layout_matches = sha256(raw[:raw.rfind(b'\r\n* $$author=')]).hexdigest() == EXCHANGE_LAYOUT_BODIES[profile.cytomat.profile_id]
        if not layout_matches or sha256(files[step_file]).hexdigest() != expected_init:
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_LAYOUT_OR_STEPS_CHANGED')

    def validate_instance_layout(self, raw, module):
        archive = HamiltonNativeArchiveInteractor()
        section, _ = archive.read_section(raw, 8)
        fields = dict(section.fields)
        rows = {fields[f'Labware.{i}.Id']: {key[len(f'Labware.{i}.'):]: value
                for key, value in fields.items() if key.startswith(f'Labware.{i}.')}
                for i in range(1, int(fields['Labware.Cnt']) + 1)}
        for name in (*module.labwares, module.labware, 'DWP96_CY'):
            row = rows.get(name, {})
            if row.get('File', '').replace('\\', '/').split('/')[-1] != 'ABg_96_VB_DWP_2200ul.rck' or row.get('Angle') != '0':
                raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_LAYOUT_OR_STEPS_CHANGED')

    def batch_prelude(self, body, files, profile):
        self.validate_dependencies(files, profile, 'execution_batch_generated.stp')
        expected = ['TRANSPORTCONTROLLER::_InitLibrary();',
            'stepResults=ML_STAR._1C0C0CB0_7C87_11D3_AD83_0004ACB1DCB2("33030301_1000_4000_8000000000000001");']
        if [line for _, line in body[:2]] != expected:
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_INITIALIZATION_CHANGED')
        return [DecodedAction('initialize', 'ML_STAR', body[1][0])], body[2:]

    def batch_fragment(self, body, cursor, profile, codec):
        rows = body[cursor:]
        if len(rows)<9 or rows[2][1]!=f'TRANSPORTCONTROLLER::IPG_DeckToCytomat(ML_STAR,{json.dumps(profile.cytomat.labware)});':
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_FRAGMENT_CHANGED')
        base = rows[:2] + rows[3:]
        fragment = codec.cytomat_fragment(base, 0, profile)
        if fragment is None:
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_FRAGMENT_CHANGED')
        actions, count = fragment
        back = count+1
        if [v for _,v in rows[back:back+2]] != [
                f'TRANSPORTCONTROLLER::IPG_CytomatToDeck(ML_STAR,{json.dumps(profile.cytomat.labware)});',
                'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);']:
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_FRAGMENT_CHANGED')
        def move(kind, function, index, location=''):
            return DecodedAction(kind, function, rows[index][0], location)
        return actions[:2] + [
            move('cy_exchange_get', 'IPG_DeckToCytomat', 2, 'deck:' + profile.cytomat.labware),
            move('cy_exchange_put', 'IPG_DeckToCytomat', 2, 'deck:DWP96_CY'),
        ] + actions[2:] + [
            move('cy_exchange_get', 'IPG_CytomatToDeck', back, 'deck:DWP96_CY'),
            move('cy_exchange_put', 'IPG_CytomatToDeck', back, 'deck:' + profile.cytomat.labware),
            move('cy_exchange_park', 'IPG_Park', back+1),
        ], count+3

    def decode(self, artifacts, entrypoint, profile, codec):
        files = codec.artifacts(artifacts)
        if set(files) - self.exchange_hashes.keys() != {entrypoint, 'layout_generated.lay', 'cytomat_exchange_generated.stp'}:
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_FILES_UNSUPPORTED')
        self.validate_dependencies(files, profile)
        lines = codec.source(files[entrypoint])
        source = '\n'.join(line for _, line in lines)
        homes = re.findall(r'IPG_DeckToCytomat\(ML_STAR,("(?:\\.|[^"\\])*")\)', source)
        if len(homes) != 1 or json.loads(homes[0]) not in (profile.cytomat.labwares or (profile.cytomat.labware,)):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_ARGUMENTS_INVALID')
        home = json.loads(homes[0])
        profile = replace(profile, cytomat=replace(profile.cytomat, labware=home))
        environment = re.findall(r'SetEnvironment\(moduleId,([\d.]+),([\d.]+),([\d.]+),([\d.]+)\)', source)
        duration = re.findall(r'holdTimer.SetTimer\(([\d.]+)\)', source)
        if len(environment) != 1 or not 1 <= len(duration) <= 72:
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_ARGUMENTS_INVALID')
        if any('.' not in value for value in environment[0]):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_ARGUMENTS_INVALID', 'Vendor float arguments required')
        values = [codec.number(v) for v in environment[0]]
        seconds = sum((codec.number(v) for v in duration), Decimal(0))
        if (not 25 <= values[0] <= 50 or any(not 0 <= v <= 100 for v in values[1:])
                or not 0 < seconds <= 72*3600 or any(not 0 < codec.number(v) <= 3600 for v in duration)):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_PARAMETERS_UNSUPPORTED')
        structure = re.sub(r'SetEnvironment\(moduleId,[^)]*\)', 'SetEnvironment(moduleId,@ENV@)', source)
        module = profile.cytomat
        structure = self.normalize_arguments(structure, module, home)
        timer_block = r'phase="SET_TIMER";\nresult=holdTimer.SetTimer\([\d.]+\);\nCheck\("SET_TIMER",result\);\nphase="WAIT_TIMER";\nresult=holdTimer.WaitTimer\(hslFalse\);\nCheck\("WAIT_TIMER",result\);'
        blocks = re.findall(timer_block, structure)
        if len(blocks) != len(duration):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_ARGUMENTS_INVALID')
        structure = re.sub('(?:'+timer_block+r'\n?)+', blocks[0]+'\n', structure)
        structure = re.sub(r'holdTimer.SetTimer\([^)]+\)', 'holdTimer.SetTimer(@SECONDS@)', structure)
        expected = ('aef345da17762cf96502b2dc814a89dd6f97518c07cf2fb82e83e705829b1acb'
                    if 'transport_sdk/Exchange.hsl' in files else self.structure_sha256)
        if sha256(structure.encode()).hexdigest() != expected:
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_STRUCTURE_CHANGED')
        parameters = tuple(zip(('temperature', 'humidity', 'co2', 'o2'), environment[0]))
        specs = [
            ('initialize', 'stepResults=ML_STAR.', '', ()),
            ('cytomat_connect', 'result=ThermoScientific_Cytomat_Interface::Initialize(', '', ()),
            ('cytomat_set_environment', 'result=ThermoScientific_Cytomat_Interface::SetEnvironment(', '', parameters),
            ('cytomat_read_environment', 'result=ThermoScientific_Cytomat_Interface::GetEnvironment(', '', ()),
            ('cy_exchange_get', 'TRANSPORTCONTROLLER::IPG_DeckToCytomat(', 'deck:' + profile.cytomat.labware, ()),
            ('cy_exchange_put', 'TRANSPORTCONTROLLER::IPG_DeckToCytomat(', 'deck:DWP96_CY', ()),
            ('cytomat_store', 'result=ThermoScientific_Cytomat_Interface::StorePlateByPosition(', f'{module.stacker}:{module.level}', ()),
            ('cytomat_retrieve', 'result=ThermoScientific_Cytomat_Interface::GetPlateByPosition(', f'{module.stacker}:{module.level}', ()),
            ('cy_exchange_get', 'TRANSPORTCONTROLLER::IPG_CytomatToDeck(', 'deck:DWP96_CY', ()),
            ('cy_exchange_put', 'TRANSPORTCONTROLLER::IPG_CytomatToDeck(', 'deck:' + profile.cytomat.labware, ()),
            ('cy_exchange_park', 'TRANSPORTCONTROLLER::IPG_Park(', '', ()),
            ('cytomat_disconnect', 'result=ThermoScientific_Cytomat_Interface::Terminate(', '', ()),
        ]
        for index, value in enumerate(duration):
            specs[7+index*2:7+index*2] = [
                ('cytomat_timer_start', 'result=holdTimer.SetTimer(', '', (('seconds',value),)),
                ('cytomat_timer_wait', 'result=holdTimer.WaitTimer(', '', ())]
        actions, offsets = [], {}
        for kind, marker, location, params in specs:
            matches = [n for n,line in lines if line.startswith(marker)]
            offset = offsets.get(marker,0) if kind.startswith('cytomat_timer_') else 0
            actions.append(DecodedAction(kind,marker.split('(')[0],matches[offset],location,parameters=params,
                                         labware=home if kind != 'initialize' else ''))
            offsets[marker] = offset+1
        actions = tuple(actions)
        identities = tuple(sorted((name, sha256(raw).hexdigest()) for name, raw in files.items()))
        digest = sha256(json.dumps(identities).encode()).hexdigest()
        return DecodedMethod(entrypoint, digest, identities, actions, codec.layout(files['layout_generated.lay']), 'batch')

    def normalize_arguments(self, source, module, home):
        """Check every actual argument before comparing the canonical structure."""
        substitutions = [
            (f'{function}(ML_STAR,{json.dumps(home)})', f'{function}(ML_STAR,"DWP96_D1")')
            for function in ('IPG_DeckToCytomat', 'IPG_CytomatToDeck')]
        substitutions.append((f'::Initialize({module.port},ThermoScientific_', '::Initialize(1,ThermoScientific_'))
        substitutions.extend((f'{function}(moduleId,{module.stacker},{module.level},hslTrue)',
                              f'{function}(moduleId,1,1,hslTrue)')
                             for function in ('StorePlateByPosition', 'GetPlateByPosition'))
        for configured, canonical in substitutions:
            if source.count(configured) != 1:
                raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_ARGUMENTS_INVALID', configured)
            source = source.replace(configured, canonical)
        return source


class HamiltonCytomatExchangeSimulationInteractor:
    """Independent gripper/occupancy transitions between the reviewed endpoints."""

    def apply(self, action, state, profile):
        if profile.cytomat is None or profile.cytomat.profile_id not in (*EXCHANGE_LAYOUT_BODIES, INSTANCE_EXCHANGE_PROFILE):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_PROFILE_REQUIRED')
        plate = profile.cytomat.labware
        endpoints = {'deck:' + profile.cytomat.labware, 'deck:DWP96_CY'}
        if (not state.cytomat_connected or state.tip_attached or Decimal(state.channel_volume_uL)
                or state.hig_spinning or state.hhs_locked or state.hhs_shaking_rpm
                or state.hhs_temperature_setpoint is not None):
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_DEVICE_BUSY')
        if action.kind == 'cy_exchange_get':
            if (action.location not in endpoints or state.gripper_plate is not None
                    or state.plate_locations.get(plate) != action.location):
                raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_GET_UNSAFE')
            state.gripper_plate = plate
            state.gripper_parked = False
            state.plate_locations[plate] = 'gripper:ipg'
        elif action.kind == 'cy_exchange_put':
            if (action.location not in endpoints or state.gripper_plate != plate
                    or state.plate_locations.get(plate) != 'gripper:ipg'
                    or action.location in state.plate_locations.values()):
                raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_PUT_UNSAFE')
            state.plate_locations[plate] = action.location
            state.gripper_plate = None
        elif action.kind == 'cy_exchange_park':
            if state.gripper_plate is not None or state.plate_locations.get(plate) != 'deck:' + plate:
                raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_PARK_UNSAFE')
            state.gripper_parked = True
        else:
            raise SimulationError('HAM_LOCAL_CYTOMAT_EXCHANGE_ACTION_UNSUPPORTED')
        state.revision += 1
        return {'kind': action.kind, 'function': action.function, 'line': action.line,
                'location': action.location, 'volume_uL': action.volume_uL,
                'parameters': dict(action.parameters), 'status': 'returned', 'revision': state.revision}
