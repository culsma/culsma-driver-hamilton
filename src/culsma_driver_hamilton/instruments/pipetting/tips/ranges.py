"""Resolve cited volume specifications for an exact channel/tip combination."""
from math import isfinite

from culsma_driver_hamilton.hardware_profile_models import HamiltonHardwareProfileRef
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
from .models import VolumeRangeEvidence, VolumeRangeOrigin


def volume_bounds(value, label):
    """Validate inclusive positive microlitre bounds, without inventing defaults."""
    if (not isinstance(value, dict)
            or any(type(value.get(k)) not in (int, float) or not isfinite(value[k]) or value[k] <= 0
                   for k in ('min_volume_uL', 'max_volume_uL'))
            or value['min_volume_uL'] > value['max_volume_uL']):
        raise MethodPreparationError('HAM_TIP_VOLUME_RANGE_INVALID', f'Invalid volume range: {label}')
    return value['min_volume_uL'], value['max_volume_uL']


def cited_range(value, origin, reference, liquid_classes=()):
    minimum, maximum = volume_bounds(value, reference.id)
    source = value.get('source')
    if (not isinstance(source, dict) or set(source) != {'title', 'location', 'locator'}
            or any(not isinstance(v, str) or not v.strip() for v in source.values())):
        raise MethodPreparationError('HAM_TIP_VOLUME_SOURCE_MISSING', reference.id)
    return VolumeRangeEvidence(origin, minimum, maximum, source['title'], source['location'],
                               source['locator'], reference, tuple(liquid_classes))


def read_volume_profile(selection, channel_model, tip_model, *, method=False, liquid_class=None, repository=None):
    """Load a pinned profile and check applicability before using any numbers."""
    if (not isinstance(selection, dict) or set(selection) != {'id', 'revision', 'sha256'}
            or not isinstance(selection['id'], str) or not selection['id']
            or type(selection['revision']) is not int or selection['revision'] < 1
            or not isinstance(selection['sha256'], str) or len(selection['sha256']) != 64):
        raise MethodPreparationError('HAM_TIP_VOLUME_PROFILE_INVALID', 'Expected a pinned id/revision/sha256 reference')
    if not isinstance(channel_model, str) or not channel_model:
        raise MethodPreparationError('HAM_TIP_CHANNEL_MODEL_MISSING', 'Volume specifications require the installed channel model')
    store = repository if repository is not None else FileHamiltonHardwareProfileRepository()
    ref = HamiltonHardwareProfileRef(**selection)
    record = store.read(ref)
    expected = 'hamilton_method_volume_v1' if method else 'hamilton_tip_volume_v1'
    if (record.get('schema') != expected or record.get('channel_model') != channel_model
            or not isinstance(record.get('tip_models'), list) or tip_model not in record['tip_models']):
        raise MethodPreparationError('HAM_TIP_VOLUME_PROFILE_MISMATCH', f'{ref.id} does not describe {channel_model}/{tip_model}')
    if method:
        classes = record.get('liquid_classes')
        if (not isinstance(classes, list) or not classes
                or any(not isinstance(v, str) or not v for v in classes) or liquid_class not in classes):
            raise MethodPreparationError('HAM_TIP_VOLUME_PROFILE_MISMATCH', f'{ref.id} does not describe liquid class {liquid_class}')
        return (cited_range(record.get('method_range'), VolumeRangeOrigin.METHOD, ref, classes),)
    return (cited_range(record.get('channel_range'), VolumeRangeOrigin.MANUFACTURER_CHANNEL, ref),
            cited_range(record.get('tip_range'), VolumeRangeOrigin.MANUFACTURER_TIP, ref))


def intersect_volume_ranges(evidence, capacity, model):
    """Combine advisory minima and hard maxima; an advisory floor cannot block."""
    if not evidence or type(capacity) not in (int, float) or not isfinite(capacity) or capacity <= 0:
        raise MethodPreparationError('HAM_TIP_VOLUME_RANGE_INVALID', model)
    minimum = max(row.minimum_uL for row in evidence)
    maximum = min(capacity, *(row.maximum_uL for row in evidence))
    return minimum, maximum


def resolve_tip_volume_range(channel, model, method, capacity, *, repository=None):
    """Separate published specifications from explicit station and legacy limits."""
    low, high = volume_bounds(channel, 'execution.channel')
    station = VolumeRangeEvidence(VolumeRangeOrigin.STATION, low, high,
        'Explicit workstation bounds (not manufacturer evidence)', 'execution.channel', 'min_volume_uL/max_volume_uL')
    if 'volume_profile' in method:
        evidence = read_volume_profile(method['volume_profile'], channel.get('model'), model, repository=repository)
        if 'method_volume_profile' in method:
            evidence += read_volume_profile(method['method_volume_profile'], channel.get('model'), model,
                method=True, liquid_class=method['liquid_class'], repository=repository)
    else:
        low, high = volume_bounds(method, model)
        evidence = (VolumeRangeEvidence(VolumeRangeOrigin.LEGACY, low, high,
            'Legacy configured range; manufacturer provenance unknown', f'execution.tip_methods.{model}',
            'min_volume_uL/max_volume_uL'),)
    evidence += (station,)
    minimum, maximum = intersect_volume_ranges(evidence, capacity, model)
    return minimum, maximum, evidence


def validate_method_volume_class(tip, liquid_class):
    """A later material-class binding must not silently reuse another method's range."""
    for row in tip.range_evidence:
        if row.origin == VolumeRangeOrigin.METHOD and liquid_class not in row.liquid_classes:
            raise MethodPreparationError('HAM_TIP_VOLUME_PROFILE_MISMATCH',
                f'{row.profile.id} does not describe liquid class {liquid_class}')
