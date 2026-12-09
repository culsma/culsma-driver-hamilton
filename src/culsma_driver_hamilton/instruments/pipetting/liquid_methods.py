"""Map source material types to installed liquid methods, independently of tip geometry."""
from culsma_driver_hamilton.instruments.pipetting.tips.ranges import TipVolumeResolver
from dataclasses import replace
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository


class HamiltonLiquidMethods:
    def __init__(self, execution, tip_models):
        self.execution, self.tip_models = execution, tip_models
        self.volume_resolver = TipVolumeResolver()
        repository = FileHamiltonHardwareProfileRepository()
        self.rules = execution.get('liquid_methods', repository.read(
            repository.reference('material_liquid_methods'))['rules'])
        if not isinstance(self.rules, list):
            raise MethodPreparationError('HAM_LIQUID_METHOD_INVALID', 'Expected liquid method rules')
        for rule in self.rules:
            if (not isinstance(rule, dict) or set(rule) != {'material_types', 'tip_model', 'dispense_mode',
                    'liquid_class', 'liquid_level', 'priority', 'basis'}
                    or not isinstance(rule['material_types'], list) or not rule['material_types']
                    or any(not isinstance(t, str) or not t for t in rule['material_types'])
                    or any(not isinstance(rule[k], str) or not rule[k].strip() for k in ('tip_model', 'liquid_class', 'basis'))
                    or rule['liquid_level'] not in ('capacitive', 'fixed_height')
                    or type(rule['priority']) is not int or rule['dispense_mode'] not in (1, 3)):
                raise MethodPreparationError('HAM_LIQUID_METHOD_INVALID', 'Invalid liquid method rule')

    def select(self, material_types, tip_rack):
        candidates = [r for r in self.rules if set(r['material_types']) & set(material_types)
                      and r['tip_model'] == self.tip_models.get(tip_rack)
                      and r['dispense_mode'] == self.execution.get('pipetting', {}).get('dispense_mode')]
        if not candidates:
            return self.default_class(tip_rack), 'configured default; no matching material method'
        highest = max(r['priority'] for r in candidates)
        winners = [r for r in candidates if r['priority'] == highest]
        if len({r['liquid_class'] for r in winners}) != 1:
            raise MethodPreparationError('HAM_LIQUID_METHOD_AMBIGUOUS', 'Conflicting material method priorities')
        return winners[0]['liquid_class'], winners[0]['basis']

    def classes_for(self, tip_rack):
        return tuple(dict.fromkeys([self.default_class(tip_rack), *(r['liquid_class'] for r in self.rules
            if r['tip_model'] == self.tip_models.get(tip_rack)
            and r['dispense_mode'] == self.execution.get('pipetting', {}).get('dispense_mode'))]))

    def default_class(self, tip_rack):
        method = self.execution.get('tip_methods', {}).get(self.tip_models.get(tip_rack))
        return method['liquid_class'] if method is not None else self.execution['liquid_class']

    def allows_capacitive(self, tip_rack, liquid_class):
        return any(r['tip_model'] == self.tip_models.get(tip_rack) and r['liquid_class'] == liquid_class
                   and r['liquid_level'] == 'capacitive'
                   and r['dispense_mode'] == self.execution.get('pipetting', {}).get('dispense_mode') for r in self.rules)

    def bind(self, plan, intent, profile):
        strokes = []
        for stroke in plan.payload.strokes:
            aliquot = intent.aliquots[stroke.aliquot_index]
            liquid, basis = self.select(aliquot.material_types, profile.tip_positions[stroke.tip_index].labware_id)
            capabilities = plan.payload.planning_context.tip_capabilities
            if capabilities:
                self.volume_resolver.validate_liquid_class(capabilities[stroke.tip_index], liquid)
            strokes.append(replace(stroke, liquid_class=liquid, liquid_method_basis=basis))
        return replace(plan, payload=replace(plan.payload, strokes=tuple(strokes)))
