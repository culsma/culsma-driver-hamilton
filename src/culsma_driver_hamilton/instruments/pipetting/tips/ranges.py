"""Resolve cited volume specifications for an exact channel/tip combination."""
from math import isfinite

from culsma_driver_hamilton.hardware_profile_models import HamiltonHardwareProfileRef
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository
from .models import VolumeRangeEvidence, VolumeRangeOrigin


class TipVolumeResolver:
    """Resolve applicable volume evidence using the supplied profile repository."""

    def __init__(self, repository=None):
        self.repository = repository

    def validate_bounds(self, value, label):
        """Validate inclusive positive microlitre bounds, without inventing defaults."""
        if (not isinstance(value, dict)
                or any(type(value.get(k)) not in (int, float) or not isfinite(value[k]) or value[k] <= 0
                       for k in ('min_volume_uL', 'max_volume_uL'))
                or value['min_volume_uL'] > value['max_volume_uL']):
            raise MethodPreparationError('HAM_TIP_VOLUME_RANGE_INVALID', f'Invalid volume range: {label}')
        return value['min_volume_uL'], value['max_volume_uL']

    def read_evidence(self, value, origin, reference, liquid_classes=()):
        minimum, maximum = self.validate_bounds(value, reference.id)
        source = value.get('source')
        if (not isinstance(source, dict) or set(source) != {'title', 'location', 'locator'}
                or any(not isinstance(v, str) or not v.strip() for v in source.values())):
            raise MethodPreparationError('HAM_TIP_VOLUME_SOURCE_MISSING', reference.id)
        return VolumeRangeEvidence(origin, minimum, maximum, source['title'], source['location'],
                                   source['locator'], reference, tuple(liquid_classes))

    def read_profile(self, selection, channel_model, tip_model, *, method=False, liquid_class=None):
        """Load a pinned profile and check applicability before using any numbers."""
        if (not isinstance(selection, dict) or set(selection) != {'id', 'revision', 'sha256'}
                or not isinstance(selection['id'], str) or not selection['id']
                or type(selection['revision']) is not int or selection['revision'] < 1
                or not isinstance(selection['sha256'], str) or len(selection['sha256']) != 64):
            raise MethodPreparationError('HAM_TIP_VOLUME_PROFILE_INVALID', 'Expected a pinned id/revision/sha256 reference')
        if not isinstance(channel_model, str) or not channel_model:
            raise MethodPreparationError('HAM_TIP_CHANNEL_MODEL_MISSING', 'Volume specifications require the installed channel model')
        store = self.repository if self.repository is not None else FileHamiltonHardwareProfileRepository()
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
            return (self.read_evidence(record.get('method_range'), VolumeRangeOrigin.METHOD, ref, classes),)
        return (self.read_evidence(record.get('channel_range'), VolumeRangeOrigin.MANUFACTURER_CHANNEL, ref),
                self.read_evidence(record.get('tip_range'), VolumeRangeOrigin.MANUFACTURER_TIP, ref))

    def combine_bounds(self, evidence, capacity, model):
        """Combine advisory minima and hard maxima; an advisory floor cannot block."""
        if not evidence or type(capacity) not in (int, float) or not isfinite(capacity) or capacity <= 0:
            raise MethodPreparationError('HAM_TIP_VOLUME_RANGE_INVALID', model)
        minimum = max(row.minimum_uL for row in evidence)
        maximum = min(capacity, *(row.maximum_uL for row in evidence))
        return minimum, maximum

    def resolve(self, channel, model, method, capacity):
        """Separate published specifications from explicit station and legacy limits."""
        low, high = self.validate_bounds(channel, 'execution.channel')
        station = VolumeRangeEvidence(VolumeRangeOrigin.STATION, low, high,
            'Explicit workstation bounds (not manufacturer evidence)', 'execution.channel', 'min_volume_uL/max_volume_uL')
        if 'volume_profile' in method:
            evidence = self.read_profile(method['volume_profile'], channel.get('model'), model)
            if 'method_volume_profile' in method:
                evidence += self.read_profile(method['method_volume_profile'], channel.get('model'), model,
                    method=True, liquid_class=method['liquid_class'])
        else:
            low, high = self.validate_bounds(method, model)
            evidence = (VolumeRangeEvidence(VolumeRangeOrigin.LEGACY, low, high,
                'Legacy configured range; manufacturer provenance unknown', f'execution.tip_methods.{model}',
                'min_volume_uL/max_volume_uL'),)
        evidence += (station,)
        minimum, maximum = self.combine_bounds(evidence, capacity, model)
        return minimum, maximum, evidence

    def validate_liquid_class(self, tip, liquid_class):
        """A later material-class binding must not silently reuse another method's range."""
        for row in tip.range_evidence:
            if row.origin == VolumeRangeOrigin.METHOD and liquid_class not in row.liquid_classes:
                raise MethodPreparationError('HAM_TIP_VOLUME_PROFILE_MISMATCH',
                    f'{row.profile.id} does not describe liquid class {liquid_class}')


# Legacy function API; internal consumers use the classes above.

def volume_bounds(value, label):
    """Compatibility entry; implementation belongs to TipVolumeResolver.validate_bounds."""
    return TipVolumeResolver().validate_bounds(value, label)


def cited_range(value, origin, reference, liquid_classes=()):
    """Compatibility entry; implementation belongs to TipVolumeResolver.read_evidence."""
    return TipVolumeResolver().read_evidence(value, origin, reference, liquid_classes)


def read_volume_profile(selection, channel_model, tip_model, *, method=False, liquid_class=None, repository=None):
    """Compatibility entry; implementation belongs to TipVolumeResolver.read_profile."""
    return TipVolumeResolver(repository=repository).read_profile(selection, channel_model, tip_model, method=method, liquid_class=liquid_class)


def intersect_volume_ranges(evidence, capacity, model):
    """Compatibility entry; implementation belongs to TipVolumeResolver.combine_bounds."""
    return TipVolumeResolver().combine_bounds(evidence, capacity, model)


def resolve_tip_volume_range(channel, model, method, capacity, *, repository=None):
    """Compatibility entry; implementation belongs to TipVolumeResolver.resolve."""
    return TipVolumeResolver(repository=repository).resolve(channel, model, method, capacity)


def validate_method_volume_class(tip, liquid_class):
    """Compatibility entry; implementation belongs to TipVolumeResolver.validate_liquid_class."""
    return TipVolumeResolver().validate_liquid_class(tip, liquid_class)
