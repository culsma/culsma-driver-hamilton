"""Resolve workstation configuration into tip capabilities; no planning or IO."""
from culsma_driver_hamilton.models import MethodPreparationError
from .models import TipMethod, TipCapability
from .ranges import TipVolumeResolver


class TipConfiguration:
    """Resolve model capabilities and installed positions through one volume resolver."""

    def __init__(self, volume_resolver=None):
        self.volume_resolver = volume_resolver if volume_resolver is not None else TipVolumeResolver()

    def methods(self, execution, catalogue):
        """Resolve method capabilities before looking for stock on this station."""
        channel = execution['channel']
        methods = execution.get('tip_methods', {})
        if not isinstance(methods, dict):
            raise MethodPreparationError('HAM_TIP_METHOD_INVALID', 'Expected methods keyed by tip model')
        result = []
        for model, method in methods.items():
            capacity = getattr(catalogue.get(model), 'tip_capacity_uL', None)
            fields = ({'volume_profile', 'liquid_class'} | ({'method_volume_profile'} & method.keys())
                      if isinstance(method, dict) and 'volume_profile' in method
                      else {'min_volume_uL', 'max_volume_uL', 'liquid_class'})
            if (capacity is None or not isinstance(method, dict)
                    or set(method) != fields
                    or not isinstance(method['liquid_class'], str) or not method['liquid_class'].strip()):
                raise MethodPreparationError('HAM_TIP_METHOD_INVALID', f'Invalid method for {model}')
            minimum, maximum, evidence = self.volume_resolver.resolve(channel, model, method, capacity)
            result.append(TipMethod(model, capacity, minimum, maximum, method['liquid_class'], evidence))
        return tuple(result)

    def capabilities(self, execution, placements, catalogue, addresses):
        """Resolve stock addresses against layout and station-configured method ranges.

        Legacy single-model pools retain their configured default. Mixed-model pools
        declare methods per model so another tip never inherits the primary's method.
        """
        configured = {method.model: method for method in self.methods(execution, catalogue)}
        result = []
        for index, (rack, _) in enumerate(addresses):
            model = placements[rack]['model']
            method = configured.get(model)
            if method is None:
                if 'tip_methods' in execution:
                    raise MethodPreparationError('HAM_TIP_METHOD_MISSING', f'Declare the installed method for {model}')
                capacity = getattr(catalogue.get(model), 'tip_capacity_uL', None)
                if capacity is None:
                    raise MethodPreparationError('HAM_BUNDLE_TIPS_INVALID', f'{rack} is not a tip rack')
                legacy = {**execution, 'tip_methods': {model: {
                    'min_volume_uL': execution['channel']['min_volume_uL'], 'max_volume_uL': execution['channel']['max_volume_uL'],
                    'liquid_class': execution['liquid_class']}}}
                method, = self.methods(legacy, catalogue)
            result.append(TipCapability(index, rack, method.model, method.capacity_uL,
                                        method.minimum_uL, method.maximum_uL, method.liquid_class, method.range_evidence))
        return tuple(result)


# Legacy function API; internal consumers use the classes above.

def configured_tip_methods(execution, catalogue):
    """Compatibility entry; implementation belongs to TipConfiguration.methods."""
    return TipConfiguration().methods(execution, catalogue)


def configured_tip_capabilities(execution, placements, catalogue, addresses):
    """Compatibility entry; implementation belongs to TipConfiguration.capabilities."""
    return TipConfiguration().capabilities(execution, placements, catalogue, addresses)
