"""Preview per-stroke aspiration method selection with projected inventory."""
from decimal import Decimal
from ..strategy_report import StrategyReport
from ..action_modules import AspirationPreviewProfile, PipettingActionModules, StrokeAspirationContext
from ..models import HamiltonLiquidPosition
from ..monitoring import PipettingMonitoring
from culsma_driver_hamilton.instruments.pipetting.aspiration.profiles import AspirationProfiles
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import remaining_after_aspiration
from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonAddressing, HamiltonDeviceLayoutInteractor
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.operations import DriverPlanningError
from culsma_driver_hamilton.instruments.pipetting.planning import HamiltonTransferTranslator


class HamiltonAspirationPreflightInteractor(AspirationProfiles):
    def __init__(self, configuration, profile):
        super().__init__(configuration, profile)
        from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
        self.configuration = configuration
        self.shared_method = HamiltonProcessingConfigurationInteractor.can_compose_method(configuration)
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        tips = self.execution['tips']
        racks = set(HamiltonTipInventoryInteractor().position_choices(configuration))
        if tips['labware']:
            racks.add(tips['labware'])
        channel = self.execution['channel']['id']
        liquid_class = self.execution['liquid_class']
        self.loaded_methods = {}
        for vessel in self.execution['capacities_uL']:
            for rack in racks:
                for support in { 'home', self.support_for(vessel, True) }:
                    for liquid_class in self.liquid_methods.classes_for(rack):
                        key = vessel, rack, channel, liquid_class, support
                        self.loaded_methods[key] = super().resolve(*key)

    def resolve(self, labware, tip_rack, channel, liquid_class, support):
        if support not in ('home', self.support_for(labware, True)):
            raise MethodPreparationError('HAM_ASPIRATION_PROFILE_INVALID', f'Unknown support for {labware}: {support}')
        return self.loaded_methods.get((labware, tip_rack, channel, liquid_class, support))

    def consumable_projection(self, stock):
        return HamiltonConsumableProjection(self, stock)

    def assess_transfer(self, intent, bindings, expectations, *, configured_plan=None):
        indexed = {b.reference: b for b in bindings}
        volumes = {item.reference: Decimal(str(item.volume_uL))
                   if getattr(item, 'physical_volume_known', True) else None for item in expectations}
        channel = self.execution['channel']
        tips = self.execution['tips']
        models = HamiltonDeviceLayoutInteractor.models
        tip = models.get(self.placements.get(tips['labware'], {}).get('model'))
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        tip_addresses = HamiltonTipInventoryInteractor().addresses(tips)
        selection = getattr(intent, 'selection_kind', None) or getattr(intent, 'self_transfer_policy', None)
        if configured_plan is None and ('tip_methods' in self.execution or selection):
            from culsma_driver_hamilton.instruments.pipetting.interactors import prepare_transfer
            configured_plan = prepare_transfer(intent, self.execution, self.placements, bindings, self.well_positions)
        if configured_plan:
            modules = PipettingActionModules.standard()
            preview = AspirationPreviewProfile(tuple(HamiltonLiquidPosition(*a) for a in tip_addresses),
                PipettingMonitoring.parse(self.execution['pipetting'].get('monitoring')))
        results = []
        stroke_index = 0
        for aliquot_index, aliquot in enumerate(intent.aliquots):
            binding = indexed[aliquot.source]
            native = HamiltonAddressing.resolve(self.well_positions, binding, self.placements)
            location = f'{binding.labware}/{binding.well}'
            row = {'step_id': intent.step_id, 'location': location, 'check': 'aspiration_method'}

            # The channel/tip limits are shared with method compilation. The
            # geometry check has no dependency on a live consumable reservation.
            if tip is None or not tip.tip_capacity_uL:
                results.append({**row, 'status': 'unknown', 'reason': 'unresolved tip capacity'})
                continue
            try:
                strokes = ([Decimal(str(s.volume_uL)) for s in configured_plan.payload.strokes
                            if s.aliquot_index == aliquot_index] if configured_plan else
                    HamiltonTransferTranslator().stroke_volumes(
                    aliquot.volume_uL, Decimal(str(channel['min_volume_uL'])),
                    Decimal(str(min(channel['max_volume_uL'], tip.tip_capacity_uL))),
                    Decimal(str(channel['volume_resolution_uL'])) if channel['volume_resolution_uL'] is not None else None,
                    max(1, len(tips['available_positions'])), intent))
            except DriverPlanningError as error:
                # Stock and method validity are checked by their owning planner.
                results.append({**row, 'status': 'unknown', 'reason': error.code})
                return results
            for amount in strokes:
                before = volumes.get(aliquot.source)
                after = remaining_after_aspiration(before, amount) if before is not None else None
                results.append({**row, 'status': 'unknown', 'reason': 'no applicable aspiration profile',
                                'stroke_index': stroke_index,
                                'volume_basis': 'live_detection' if before is None else 'projected_inventory',
                                'before_uL': None if before is None else float(before),
                                'aspirate_uL': float(amount),
                                'after_uL': None if after is None else float(after)})
                try:
                    tip_rack = tip_addresses[stroke_index][0] if stroke_index < len(tip_addresses) else tips['labware']
                    if configured_plan:
                        tip_rack = tip_addresses[configured_plan.payload.strokes[stroke_index].tip_index][0]
                    liquid_class, basis = self.liquid_methods.select(getattr(aliquot, 'material_types', ()), tip_rack)
                    results[-1].update(liquid_class=liquid_class, liquid_method_basis=basis)
                    support = self.support_for(binding.labware,
                        getattr(intent, 'producer_step_id', None) is not None
                        and getattr(intent, 'selection_kind', None) is None)
                    selected = None
                    if configured_plan:
                        stroke = configured_plan.payload.strokes[stroke_index]
                        selected = modules.select_aspiration(StrokeAspirationContext(
                            configured_plan, stroke, preview, self, before, support))
                    if selected is None:
                        selected = self.select(binding.labware, native, tip_rack, channel['id'],
                                               liquid_class, support, before, amount)
                except MethodPreparationError as error:
                    results[-1].pop('reason')
                    results[-1].update(status='incompatible', message=f'{error.code}: {error}')
                    return results
                if selected:
                    results[-1].pop('reason', None)
                    fixed = selected.mode != 'detected' and not selected.uses_following
                    results[-1].update(status='method_selected', stroke_index=stroke_index,
                        aspiration_strategy=StrategyReport.aspiration(selected),
                        aspiration_mode=selected.mode, fixed_height_mm=float(selected.height_mm) if fixed else None,
                        evidence=selected.evidence)
                    if selected.mode == 'aspirate_all':
                        results[-1].update(selected.emptying_report())
                if after is not None:
                    volumes[aliquot.source] = after
                if volumes.get(intent.target) is not None:
                    volumes[intent.target] += amount
                stroke_index += 1
        return results


class HamiltonConsumableProjection:
    """Freeze a private load, then advance only the planner's tip identities."""
    def __init__(self, assessor, stock):
        from copy import copy
        from ..tips.state import HamiltonTipState
        from ..tips.inventory import HamiltonTipInventoryInteractor
        tips = HamiltonTipState(assessor.configuration)
        loads = {name: row['load'] for name, row in stock.items() if row.get('load')}
        if loads:
            tips.restore_supply_loads(loads)
        used = {name: row['current_load_consumed'] for name, row in stock.items()
                if row.get('current_load_consumed') is not None}
        blocked = {name: row['blocked'] for name, row in stock.items() if row.get('blocked')}
        if blocked:
            tips.restore_consumable_positions(used, [{'positions': blocked,
                'consumption': {name: len(values) for name, values in blocked.items()}}])
        elif used:
            tips.restore_consumables(used)
        self.assessor = copy(assessor)
        self.assessor.execution = tips.preparation_settings()
        self.addresses = HamiltonTipInventoryInteractor().addresses(self.assessor.execution['tips'])
        self.previous = None
        self.context = None

    def break_sequence(self):
        self.previous = None

    def project_transfer(self, intent, bindings, expectations):
        from dataclasses import replace
        from ..interactors import transfer_inputs
        from ..planning import advance_context
        from ..tips.lifecycle import TipLifecycle
        config = self.assessor.execution
        converted, context = transfer_inputs(intent, config, self.assessor.placements,
                                             bindings, self.assessor.well_positions)
        if self.context is not None:
            context = replace(context, next_tip_index=self.context.next_tip_index,
                              consumed_tip_indices=self.context.consumed_tip_indices)
        held = None
        if self.previous is not None and self.assessor.shared_method:
            prior, tip_index = self.previous
            order = (prior.step_id, converted.step_id)
            if converted.step_id in TipLifecycle().find_mix_continuations(
                    (prior, converted), order, context.max_volume_uL, {},
                    config['pipetting'].get('mix_with_dispense_tip', False)):
                held = tip_index
        if held is not None:
            context = (replace(context, held_tip_index=held) if context.tip_capabilities else
                       replace(context, next_tip_index=held))
        plan = HamiltonTransferTranslator().prepare(converted, context)
        checks = self.assessor.assess_transfer(intent, bindings, expectations, configured_plan=plan)
        requirements = {}
        for stroke in plan.payload.strokes:
            if stroke.pickup and stroke.tip_index != held:
                rack, _ = self.addresses[stroke.tip_index]
                requirements[rack] = requirements.get(rack, 0) + 1
        self.context = advance_context(context, plan)
        self.previous = converted, plan.payload.strokes[-1].tip_index
        return checks, requirements
