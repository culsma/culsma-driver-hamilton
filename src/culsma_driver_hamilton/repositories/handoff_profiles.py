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


def profile_reference(ref):
    if (not isinstance(ref, dict) or set(ref) != {'id', 'revision', 'sha256'}
            or not isinstance(ref['id'], str) or not ref['id']
            or type(ref['revision']) is not int or ref['revision'] < 1
            or not isinstance(ref['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', ref['sha256'])):
        raise invalid('Expected a versioned profile reference')
    return HamiltonHardwareProfileRef(**ref)


def bundle_selection(selection):
    if not isinstance(selection, dict) or set(selection) != {'bundle_sha256', 'model_id'}:
        raise invalid('Expected a pinned bundle and model ID')
    digest, key = selection['bundle_sha256'], selection['model_id']
    if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise invalid('Invalid bundle digest')
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', key):
        raise invalid('Invalid model ID')
    return digest, key


def parse_bundle(raw):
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
            models[key] = MountedTraverseProfile(*bundle_selection(row['handoff_profile']),
                profile_reference(row['clearance_profile']), profile_reference(row['tip_profile']),
                PipetteTraverse.from_json(row['pipette_traverse']))
            continue
        if set(row) != {'model_id', 'support_profile', 'offset_mm'}:
            raise invalid('Expected model_id, support_profile and offset_mm')
        ref, offset = profile_reference(row['support_profile']), row['offset_mm']
        if (not isinstance(offset, list) or len(offset) != 3
                or any(type(v) not in (float, int) or not -1e308 < v < 1e308 for v in offset)
                or offset[2] <= 0):
            raise invalid('Expected a finite XYZ offset with positive mounted height in mm')
        models[key] = HandoffGeometry(key, ref, tuple(offset))
    return models


def bundle_store():
    configured = os.environ.get('CULSMA_HAMILTON_PROFILE_STORE')
    return Path(configured) if configured else Path.home() / '.culsma' / 'hamilton' / 'profile-bundles'


def read_bytes(path):
    with path.open('rb') as stream:
        return stream.read(MAX_BYTES + 1)


def install_bundle(source, store):
    raw = read_bytes(source)
    models = parse_bundle(raw)
    digest = sha256(raw).hexdigest()
    store.mkdir(parents=True, exist_ok=True)
    target = store / (digest + '.json')
    # Concurrent installations of identical bytes publish the same immutable content.
    with NamedTemporaryFile(dir=store, delete=False) as stream:
        staging = Path(stream.name)
    try:
        staging.write_bytes(raw)
        staging.replace(target)
    finally:
        staging.unlink(missing_ok=True)
    return [{'bundle_sha256': digest, 'model_id': key} for key in models]


def load_model(selection, store):
    digest, key = bundle_selection(selection)
    try:
        raw = read_bytes(store / (digest + '.json'))
    except OSError as error:
        raise invalid('Pinned handoff bundle unavailable: ' + digest) from error
    if sha256(raw).hexdigest() != digest:
        raise invalid('Handoff bundle content changed')
    models = parse_bundle(raw)
    if key not in models:
        raise invalid('Pinned model missing from bundle')
    return models[key]


def load_geometry(selection, support, store):
    model = load_model(selection, store)
    if not isinstance(model, HandoffGeometry) or model.support != support:
        raise invalid('Model or support profile does not match the selected installation')
    return model


def load_traverse(selection, handoff_selection, store):
    model = load_model(selection, store)
    if (not isinstance(model, MountedTraverseProfile)
            or (model.handoff_digest, model.handoff_model) != bundle_selection(handoff_selection)):
        raise invalid('Traverse profile does not match the installed handoff geometry')
    return model
