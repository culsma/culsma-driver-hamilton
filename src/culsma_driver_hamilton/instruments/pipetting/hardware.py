"""Resolve selected pipetting methods for installed vessel geometry."""
from copy import deepcopy
from dataclasses import asdict


def transfer_profiles(configuration, hardware, settings, operations):
    models = {row['id']: row['model'] for row in configuration['layout']['layout']['objects']}
    matches = {}
    for op in operations:
        intent = op.intent
        if not hasattr(intent, 'aliquots'):
            continue
        addresses = {b.reference.container_id: b.labware for b in op.bindings}
        vessels = [intent.target, *(a.source for a in intent.aliquots)]
        containers = {models[addresses[v.container_id]] for v in vessels}
        if 'tip_methods' in settings:
            from culsma_driver_hamilton.instruments.pipetting.interactors import prepare_transfer
            from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
            from culsma_driver_hamilton.instruments.pipetting.liquid_methods import HamiltonLiquidMethods
            placements = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
            plan = prepare_transfer(intent, settings, placements, op.bindings,
                                    configuration.get('well_positions'))
            methods = HamiltonLiquidMethods(settings, {name:p['model'] for name,p in placements.items()})
            selected = {model: [] for model in containers}
            from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
            stock = HamiltonTipInventoryInteractor().addresses(settings['tips'])
            for stroke in plan.payload.strokes:
                rack, position = stock[stroke.tip_index]
                per_tip = deepcopy(settings)
                per_tip['tips'] = {'labware': rack, 'available_positions': [position]}
                per_tip['liquid_class'] = methods.select(
                    getattr(intent.aliquots[stroke.aliquot_index], 'material_types', ()), rack)[0]
                for model in containers:
                    reference = asdict(hardware.validate_transfer(configuration, model, per_tip))
                    if reference not in selected[model]:
                        selected[model].append(reference)
            matches[intent.step_id] = selected
            continue
        matches[intent.step_id] = {model: asdict(hardware.validate_transfer(
            configuration, model, settings))
            for model in sorted(containers)}
    return matches

