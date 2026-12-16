"""Prepare resolved pipetting requests for CLI/OS consumers without execution."""
from .configuration import planning_context


def prepare_transfer(intent, execution, placements, bindings, well_positions=None):
    """Use the production translator for OS applicability and aspiration previews."""
    from culsma_driver_hamilton.instruments.pipetting.planning import HamiltonTransferTranslator
    converted, context = transfer_inputs(intent, execution, placements, bindings, well_positions)
    return HamiltonTransferTranslator().prepare(converted, context)


def transfer_inputs(intent, execution, placements, bindings, well_positions=None):
    from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonAddressing, HamiltonDeviceLayoutInteractor
    from culsma_driver_hamilton.operations import ResolvedContainerRef, TransferAliquot, TransferIntent
    from culsma_driver_hamilton.instruments.pipetting.models import HamiltonDeviceContext, HamiltonContainerBinding, HamiltonLiquidPosition
    catalogue = HamiltonDeviceLayoutInteractor.models
    converted = TransferIntent(intent.step_id, ResolvedContainerRef(intent.target.container_id),
        tuple(TransferAliquot(ResolvedContainerRef(a.source.container_id), a.volume_uL,
              tuple(getattr(a, 'material_types', ()))) for a in intent.aliquots),
        intent.span, tuple(intent.requirements), tuple(intent.constraint_options), tuple(intent.environment_requirements),
        'pipette_mix' if (getattr(intent, 'selection_kind', None) == 'pipette_mix'
                         or getattr(intent, 'self_transfer_policy', None) == 'pipette_mix') else None)
    physical = tuple(HamiltonContainerBinding(ResolvedContainerRef(b.reference.container_id),
        HamiltonLiquidPosition(b.labware, HamiltonAddressing.resolve(well_positions, b, placements)))
        for b in bindings)
    context = planning_context(execution, placements, catalogue, physical)
    return converted, context
