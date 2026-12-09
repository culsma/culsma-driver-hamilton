"""Immutable, data-only handoff geometry for the zero-degree mounted plate route."""
import json
import os
import re
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..hardware_profile_models import HamiltonHardwareProfileRef, MountedTraverseProfile
from ..models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse

SCHEMA = 'hamilton_mounted_handoff_v1'
TRAVERSE_SCHEMA = 'hamilton_mounted_pipette_traverse_v1'
MAX_BYTES = 1024 * 1024


def invalid(message):
    return MethodPreparationError('HAM_HANDOFF_PROFILE_INVALID', message)


@dataclass(frozen=True)
class HandoffGeometry:
    model_id: str
    support: HamiltonHardwareProfileRef
    offset_mm: tuple[float, float, float]

    def endpoint(self, origin):
        result = tuple(float(Decimal(str(v)) + Decimal(str(delta)))
                       for v, delta in zip(origin, self.offset_mm, strict=True))
        if not all(isfinite(v) for v in result):
            raise invalid('Non-finite handoff position')
        return result


class HandoffProfileRepository:
    """Validate, install and read pinned handoff profiles from one explicit store."""

    def __init__(self, store=None):
        self.store = Path(store) if store is not None else self.default_store()

    def profile_reference(self, ref):
        if (not isinstance(ref, dict) or set(ref) != {'id', 'revision', 'sha256'}
                or not isinstance(ref['id'], str) or not ref['id']
                or type(ref['revision']) is not int or ref['revision'] < 1
                or not isinstance(ref['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', ref['sha256'])):
            raise invalid('Expected a versioned profile reference')
        return HamiltonHardwareProfileRef(**ref)

    def bundle_selection(self, selection):
        if not isinstance(selection, dict) or set(selection) != {'bundle_sha256', 'model_id'}:
            raise invalid('Expected a pinned bundle and model ID')
        digest, key = selection['bundle_sha256'], selection['model_id']
        if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
            raise invalid('Invalid bundle digest')
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', key):
            raise invalid('Invalid model ID')
        return digest, key

    def parse_bundle(self, raw):
        if len(raw) > MAX_BYTES:
            raise invalid('Bundle exceeds 1 MiB')
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != {'schema', 'models'}
                or data['schema'] not in (SCHEMA, TRAVERSE_SCHEMA)
                or not isinstance(data['models'], list) or not data['models']):
            raise invalid('Expected a supported schema and a nonempty model list')
        models = {}
        for row in data['models']:
            key = row.get('model_id') if isinstance(row, dict) else None
            if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', key) or key in models:
                raise invalid('Expected a unique model ID')
            if data['schema'] == TRAVERSE_SCHEMA:
                if set(row) != {'model_id', 'handoff_profile', 'clearance_profile', 'tip_profile', 'pipette_traverse'}:
                    raise invalid('Expected pinned geometry, clearance, tip and absolute traversal heights')
                models[key] = MountedTraverseProfile(*self.bundle_selection(row['handoff_profile']),
                    self.profile_reference(row['clearance_profile']), self.profile_reference(row['tip_profile']),
                    PipetteTraverse.from_json(row['pipette_traverse']))
                continue
            if set(row) != {'model_id', 'support_profile', 'offset_mm'}:
                raise invalid('Expected model_id, support_profile and offset_mm')
            ref, offset = self.profile_reference(row['support_profile']), row['offset_mm']
            if (not isinstance(offset, list) or len(offset) != 3
                    or any(type(v) not in (float, int) or not -1e308 < v < 1e308 for v in offset)
                    or offset[2] <= 0):
                raise invalid('Expected a finite XYZ offset with positive mounted height in mm')
            models[key] = HandoffGeometry(key, ref, tuple(offset))
        return models

    def default_store(self):
        configured = os.environ.get('CULSMA_HAMILTON_PROFILE_STORE')
        return Path(configured) if configured else Path.home() / '.culsma' / 'hamilton' / 'profile-bundles'

    def read_bytes(self, path):
        with path.open('rb') as stream:
            return stream.read(MAX_BYTES + 1)

    def install_bundle(self, source):
        raw = self.read_bytes(source)
        models = self.parse_bundle(raw)
        digest = sha256(raw).hexdigest()
        self.store.mkdir(parents=True, exist_ok=True)
        target = self.store / (digest + '.json')
        # Concurrent installations of identical bytes publish the same immutable content.
        with NamedTemporaryFile(dir=self.store, delete=False) as stream:
            staging = Path(stream.name)
        try:
            staging.write_bytes(raw)
            staging.replace(target)
        finally:
            staging.unlink(missing_ok=True)
        return [{'bundle_sha256': digest, 'model_id': key} for key in models]

    def load_model(self, selection):
        digest, key = self.bundle_selection(selection)
        try:
            raw = self.read_bytes(self.store / (digest + '.json'))
        except OSError as error:
            raise invalid('Pinned handoff bundle unavailable: ' + digest) from error
        if sha256(raw).hexdigest() != digest:
            raise invalid('Handoff bundle content changed')
        models = self.parse_bundle(raw)
        if key not in models:
            raise invalid('Pinned model missing from bundle')
        return models[key]

    def load_geometry(self, selection, support):
        model = self.load_model(selection)
        if not isinstance(model, HandoffGeometry) or model.support != support:
            raise invalid('Model or support profile does not match the selected installation')
        return model

    def load_traverse(self, selection, handoff_selection):
        model = self.load_model(selection)
        if (not isinstance(model, MountedTraverseProfile)
                or (model.handoff_digest, model.handoff_model) != self.bundle_selection(handoff_selection)):
            raise invalid('Traverse profile does not match the installed handoff geometry')
        return model


# Legacy function API; internal consumers use the classes above.

def profile_reference(ref):
    """Compatibility entry; implementation belongs to HandoffProfileRepository.profile_reference."""
    return HandoffProfileRepository().profile_reference(ref)


def bundle_selection(selection):
    """Compatibility entry; implementation belongs to HandoffProfileRepository.bundle_selection."""
    return HandoffProfileRepository().bundle_selection(selection)


def parse_bundle(raw):
    """Compatibility entry; implementation belongs to HandoffProfileRepository.parse_bundle."""
    return HandoffProfileRepository().parse_bundle(raw)


def bundle_store():
    """Compatibility entry; implementation belongs to HandoffProfileRepository.default_store."""
    return HandoffProfileRepository().default_store()


def read_bytes(path):
    """Compatibility entry; implementation belongs to HandoffProfileRepository.read_bytes."""
    return HandoffProfileRepository().read_bytes(path)


def install_bundle(source, store):
    """Compatibility entry; implementation belongs to HandoffProfileRepository.install_bundle."""
    return HandoffProfileRepository(store=store).install_bundle(source)


def load_model(selection, store):
    """Compatibility entry; implementation belongs to HandoffProfileRepository.load_model."""
    return HandoffProfileRepository(store=store).load_model(selection)


def load_geometry(selection, support, store):
    """Compatibility entry; implementation belongs to HandoffProfileRepository.load_geometry."""
    return HandoffProfileRepository(store=store).load_geometry(selection, support)


def load_traverse(selection, handoff_selection, store):
    """Compatibility entry; implementation belongs to HandoffProfileRepository.load_traverse."""
    return HandoffProfileRepository(store=store).load_traverse(selection, handoff_selection)
