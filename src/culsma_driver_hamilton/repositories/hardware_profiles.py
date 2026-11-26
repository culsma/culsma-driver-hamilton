"""Read versioned Hamilton operation profiles shipped with the driver."""
from hashlib import sha256
from importlib.resources import files
import json

from ..hardware_profile_models import HamiltonHardwareProfileRef
from ..models import MethodPreparationError


class FileHamiltonHardwareProfileRepository:
    def __init__(self):
        self.root = files('culsma_driver_hamilton').joinpath('profiles')
        raw = self.root.joinpath('index.json').read_bytes()
        self.index_sha256 = sha256(raw).hexdigest()
        self.index = json.loads(raw)

    def family_records(self, family):
        for identity, entry in self.index.items():
            if entry['path'].split('/')[0] == family:
                ref = self.reference(identity)
                yield ref, self.read(ref)

    def reference(self, identity, revision=None):
        if not isinstance(identity, str) or identity not in self.index:
            raise MethodPreparationError('HAM_HARDWARE_PROFILE_UNKNOWN', 'Unknown Hamilton hardware profile')
        entry = self.index[identity]
        if revision is not None and revision != entry['revision']:
            entry = next((v for v in entry.get('previous', []) if v['revision'] == revision), None)
            if entry is None:
                raise MethodPreparationError('HAM_HARDWARE_PROFILE_CHANGED', identity)
        return HamiltonHardwareProfileRef(identity, entry['revision'], entry['sha256'])

    def select(self, family, **criteria):
        """Return the unique current profile for an exact hardware combination."""
        if not criteria:
            raise MethodPreparationError('HAM_HARDWARE_PROFILE_MATCH_INVALID', 'Hardware criteria required')
        matches = []
        for identity, entry in self.index.items():
            if entry['path'].split('/')[0] != family:
                continue
            ref = self.reference(identity)
            profile = self.read(ref)
            for key, required in criteria.items():
                accepted = profile.get(key, [])
                options = accepted if isinstance(accepted, list) else [accepted]
                if required not in options:
                    break
            else:
                matches.append(ref)
        if len(matches) != 1:
            raise MethodPreparationError('HAM_HARDWARE_PROFILE_MATCH_INVALID',
                f'Expected one {family} profile for {criteria}, found {len(matches)}')
        return matches[0]

    def handling(self, plate_model, gripper, side, angle):
        return self.select('handling', plate_model=plate_model, gripper=gripper,
                           side=side.value, native_angle_deg=angle)

    def read(self, reference):
        entry = self.index.get(reference.id, {})
        versions = [entry, *entry.get('previous', [])]
        version = next((v for v in versions if v.get('revision') == reference.revision
                        and v.get('sha256') == reference.sha256), None)
        if version is None:
            raise MethodPreparationError('HAM_HARDWARE_PROFILE_CHANGED', reference.id)
        raw = self.root.joinpath(*version['path'].split('/')).read_bytes()
        if sha256(raw).hexdigest() != reference.sha256:
            raise MethodPreparationError('HAM_HARDWARE_PROFILE_CHANGED', reference.id)
        value = json.loads(raw)
        if (value.get('id'), value.get('revision')) != (reference.id, reference.revision):
            raise MethodPreparationError('HAM_HARDWARE_PROFILE_CHANGED', reference.id)
        return value
