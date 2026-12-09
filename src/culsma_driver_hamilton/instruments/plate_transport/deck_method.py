"""Reuse the commissioned ABgene short-span pickup for a deck-to-deck route.

This is the Cytomat pickup combination, not a numeric cast of ORIENTATION.
The new E1 placement route still requires its own physical acceptance.
"""
from hashlib import sha256
from importlib.resources import files
import json

from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
from culsma_driver_hamilton.hardware_profile_models import HamiltonGripSide
from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository


class HamiltonDeckTransportMethodInteractor:
    profile_sha256 = '8947c3ab485e562759572d0d55e0cc2bb6a743174f43ea1b6ea25740bbdb09c3'
    legacy_profile_sha256 = 'fa2bee7d8b01dadfb0e22c325f84a6fed495147286890d40e472d2fe64993139'
    model = 'ABg_96_VB_DWP_2200ul'

    def __init__(self, reference=None, repository=None):
        repository = repository or FileHamiltonHardwareProfileRepository()
        self.reference = reference or repository.handling(self.model, 'iswap', HamiltonGripSide.SHORT, 0)
        self.handling = repository.read(self.reference)
        if (self.handling['gripper'] != 'iswap'
                or HamiltonGripSide(self.handling['side']) != HamiltonGripSide.SHORT
                or self.handling['native_records_sha256'] not in (self.profile_sha256, self.legacy_profile_sha256)):
            raise MethodPreparationError('HAM_MOTION_PROFILE_CHANGED', self.reference.id)

    def profile(self):
        raw = files('culsma_driver_hamilton').joinpath('templates/hig_transport/deck_records.json').read_bytes()
        if sha256(raw).hexdigest() != self.profile_sha256:
            raise MethodPreparationError('HAM_MOTION_PROFILE_CHANGED', 'Review the pinned deck transport records')
        return json.loads(raw)

    def records(self):
        return {row['phase']: row for row in self.profile()['records']}

    def validate(self, source, target):
        if any(row.get('model') != self.handling['plate_model']
               or row.get('native_angle_deg') != self.handling['native_angle_deg']
               for row in (source, target)):
            raise MethodPreparationError('HAM_HHS_TRANSPORT_PROFILE_INVALID',
                'The commissioned short-span pickup requires zero-angle ABgene plates at both endpoints')

    def grip_declaration(self):
        grip = self.handling
        return (f'variable culsmaDeckGripWidth({grip["width_mm"]}),culsmaDeckOpenWidth({grip["open_width_mm"]}),'
                f'culsmaDeckGripHeight({grip["grip_height_mm"]});')

    def declarations(self):
        return ['sequence culsmaDeckSource;', 'sequence culsmaDeckTarget;', self.grip_declaration()]

    def route_function(self):
        grip = self.handling
        return ['function SetDeckTransportRoute(string source,string target) void {',
                'sequence emptySequence; culsmaDeckSource=emptySequence; culsmaDeckTarget=emptySequence;',
                'culsmaDeckSource.Add(source,"1"); culsmaDeckTarget.Add(target,"1");',
                'culsmaDeckSource.SetCurrentPosition(1); culsmaDeckSource.SetMax(1);',
                'culsmaDeckTarget.SetCurrentPosition(1); culsmaDeckTarget.SetMax(1);',
                f'Trace("[CULSMA_DECK_TRANSPORT] short_span native_side=0 inverse=1 grip={grip["width_mm"]:g} '
                f'open={grip["open_width_mm"]:g} height={grip["grip_height_mm"]:g} source=",source," target=",target);',
                '}']

    def route(self, source, target):
        rows = self.records()
        body = [f'SetDeckTransportRoute({hsl_string(source)},{hsl_string(target)});']
        for phase in ('GET_DECK_SHORT', 'PUT_DECK'):
            row = rows[phase]
            body += [f'stepResults=ML_STAR._{row["command"]}("{row["guid"]}");',
                     f'Trace("[CULSMA_DECK_TRANSPORT] {phase} returned");']
        body += ['TRANSPORTCONTROLLER::IPG_Park(ML_STAR);']
        return body
