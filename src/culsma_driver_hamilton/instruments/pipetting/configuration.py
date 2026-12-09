"""One configuration boundary for preview and compiled pipetting plans."""
from math import isfinite
from culsma_driver_hamilton.models import MethodPreparationError
from .models import HamiltonDeviceContext
from .tips.configuration import configured_tip_capabilities, configured_tip_methods
from .tips.inventory import HamiltonTipInventoryInteractor


def planning_context(execution, placements, catalogue, bindings):
    channel, tips = execution['channel'], execution['tips']
    addresses = HamiltonTipInventoryInteractor().addresses(tips)
    if not addresses:
        raise MethodPreparationError('HAM_TIPS_EXHAUSTED', 'No configured tips remain')
    maximum = channel['max_volume_uL']
    if type(maximum) not in (int, float) or not isfinite(maximum) or maximum <= 0:
        raise MethodPreparationError('HAM_BUNDLE_CAPACITY_INVALID', 'Finite positive declared capacity required')
    methods, capabilities = (), ()
    if 'tip_methods' in execution:
        methods = configured_tip_methods(execution, catalogue)
        capabilities = configured_tip_capabilities(execution, placements, catalogue, addresses)
        maximum = max(t.maximum_uL for t in capabilities)
    else:
        if len({placements[rack]['model'] for rack, _ in addresses}) > 1:
            raise MethodPreparationError('HAM_TIP_METHOD_MISSING', 'Mixed models require their configured tip methods')
        model = catalogue[placements[tips['labware']]['model']]
        maximum = min(float(maximum), model.tip_capacity_uL)
    return HamiltonDeviceContext(execution['environment_id'], tuple(bindings), channel['id'],
        channel['min_volume_uL'], maximum, execution['liquid_class'], tips['labware'],
        len(addresses), volume_resolution_uL=channel['volume_resolution_uL'],
        tip_capabilities=capabilities, tip_methods=methods)
