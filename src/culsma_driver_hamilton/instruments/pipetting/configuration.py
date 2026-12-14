"""One configuration boundary for preview and compiled pipetting plans."""
from culsma_driver_hamilton.diagnostics.definitions import HamiltonDiagnosticCode
from culsma_driver_hamilton.diagnostics.reporting import HamiltonDiagnostics
from culsma_driver_hamilton.instruments.pipetting.tips.configuration import TipConfiguration
from math import isfinite
from culsma_driver_hamilton.models import MethodPreparationError
from .models import HamiltonDeviceContext
from .tips.inventory import HamiltonTipInventoryInteractor


def planning_context(execution, placements, catalogue, bindings):
    channel, tips = execution['channel'], execution['tips']
    inventory = HamiltonTipInventoryInteractor()
    addresses = inventory.addresses({**tips, 'available_positions': inventory.selected(tips, tips['available_positions'])})
    if not addresses:
        raise HamiltonDiagnostics.preparation_error(HamiltonDiagnosticCode.STOCK_EMPTY,
            'No configured tips remain', {'available': 0})
    maximum = channel['max_volume_uL']
    if type(maximum) not in (int, float) or not isfinite(maximum) or maximum <= 0:
        raise MethodPreparationError('HAM_BUNDLE_CAPACITY_INVALID', 'Finite positive declared capacity required')
    methods, capabilities = (), ()
    tip_configuration = TipConfiguration()
    if 'tip_methods' in execution:
        methods = tip_configuration.methods(execution, catalogue)
        capabilities = tip_configuration.capabilities(execution, placements, catalogue, addresses)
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
