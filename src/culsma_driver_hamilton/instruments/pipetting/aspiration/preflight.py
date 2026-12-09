"""Preview per-stroke aspiration method selection with projected inventory."""
from decimal import Decimal
from culsma_driver_hamilton.instruments.pipetting.aspiration.profiles import AspirationProfiles
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import remaining_after_aspiration
from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.operations import DriverPlanningError
from culsma_driver_hamilton.instruments.pipetting.planning import HamiltonTransferTranslator


class HamiltonAspirationPreflightInteractor(AspirationProfiles):
    def __init__(self, configuration, profile):
        super().__init__(configuration, profile)
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        tips = self.execution['tips']
        racks = {rack for rack, _ in HamiltonTipInventoryInteractor().addresses(tips)}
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

    def assess_transfer(self, intent, bindings, expectations):
        indexed = {b.reference: b for b in bindings}
        volumes = {item.reference: Decimal(str(item.volume_uL))
                   if getattr(item, 'physical_volume_known', True) else None for item in expectations}
        channel = self.execution['channel']
        tips = self.execution['tips']
        models = HamiltonDeviceLayoutInteractor.models
        tip = models.get(self.placements.get(tips['labware'], {}).get('model'))
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        tip_addresses = HamiltonTipInventoryInteractor().addresses(tips)
        configured_plan = None
        if 'tip_methods' in self.execution:
            from culsma_driver_hamilton.instruments.pipetting.interactors import prepare_transfer
            configured_plan = prepare_transfer(intent, self.execution, self.placements, bindings, self.well_positions)
        results = []
        stroke_index = 0
        for aliquot_index, aliquot in enumerate(intent.aliquots):
            binding = indexed[aliquot.source]
            native = self.well_positions.get(binding.labware, {}).get(binding.well, binding.well)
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
                    selected = self.select(binding.labware, native, tip_rack, channel['id'],
                        liquid_class, self.support_for(binding.labware,
                            getattr(intent, 'producer_step_id', None) is not None
                            and getattr(intent, 'selection_kind', None) is None),
                        before, amount)
                except MethodPreparationError as error:
                    results[-1].pop('reason')
                    results[-1].update(status='incompatible', message=f'{error.code}: {error}')
                    return results
                if selected:
                    results[-1].pop('reason', None)
                    results[-1].update(status='method_selected', stroke_index=stroke_index,
                        aspiration_mode=selected.mode, fixed_height_mm=float(selected.height_mm) if selected.mode in ('fixed', 'aspirate_all') else None,
                        evidence=selected.evidence)
                if after is not None:
                    volumes[aliquot.source] = after
                if volumes.get(intent.target) is not None:
                    volumes[intent.target] += amount
                stroke_index += 1
        return results
