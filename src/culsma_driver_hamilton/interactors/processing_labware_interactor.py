"""Bind processing fixtures to admitted plates, independently of deck format.

The plate has a deck address. An external instrument and its internal storage
are configured by the processing module, not invented as deck occupants here.
"""
from .device_layout_interactor import HamiltonDeviceLayoutInteractor
from ..layout_models import HamiltonLayoutCatalogue
from ..models import MethodPreparationError
from copy import deepcopy


class HamiltonProcessingLabwareInteractor:
    def compatible_models(self, configuration, settings, code, *, tubes=False):
        """Resolve a legacy sample reference once into a model contract."""
        placements = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
        models = settings.get('labware_models')
        if models is None:
            names = settings.get('labware')
            if tubes and isinstance(names, str):
                names = [names]
            if (not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names)
                    or len(set(names)) != len(names)):
                raise MethodPreparationError(code, 'Declare compatible labware models')
            models = [placements.get(name, {}).get('model') for name in names]
        if (not isinstance(models, list) or not models
                or any(not isinstance(model, str) or model not in HamiltonDeviceLayoutInteractor.models
                       or HamiltonDeviceLayoutInteractor.models[model].category != 'labware'
                       or (HamiltonDeviceLayoutInteractor.models[model].geometry is None) != tubes for model in models)):
            raise MethodPreparationError(code, 'Known compatible container models are required')
        return list(dict.fromkeys(models))

    def resolve(self, configuration, settings, code, *, tubes=False):
        """Resolve compatible inventory; an installed instrument may be empty."""
        models = self.compatible_models(configuration, settings, code, tubes=tubes)
        value = deepcopy(settings)
        value.pop('labware_models', None)
        placements = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
        capacity = configuration['execution']['capacities_uL']
        value['labware'] = [name for name, placement in placements.items()
                            if placement.get('model') in models and name in capacity]
        return value

    def select(self, targets, bindings, allowed, code):
        """Resolve the plate from this operation's target bindings."""
        indexed = {b.reference.container_id: b for b in bindings}
        ids = {target.container_id for target in targets}
        if not ids or not ids <= indexed.keys() or len(indexed) != len(bindings):
            raise MethodPreparationError(code, 'Distinct bound targets are required')
        plates = {indexed[key].labware for key in ids}
        if len(plates) != 1 or not plates <= set(allowed):
            raise MethodPreparationError(code, 'One compatible plate is required for this operation')
        return next(iter(plates))

    def native_candidates(self, configuration, names, model, angle):
        """Filter inventory by a registered pickup geometry, without binding it."""
        placements = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
        return [name for name in names if placements[name]['model'] == model
                and placements[name].get('native_angle_deg', 0) == angle]

    def require_tube_positions(self, configuration, labware, positions, code):
        placement = HamiltonDeviceLayoutInteractor.project(configuration['layout']).get(labware, {})
        model = HamiltonDeviceLayoutInteractor.models.get(placement.get('model'))
        if model is None or labware not in configuration['execution']['capacities_uL']:
            raise MethodPreparationError(code, 'Installed tube positions are required')
        self.require_model_positions(model, positions, code)
        return model

    def require_model_positions(self, model, positions, code):
        if (model.category != 'labware' or model.geometry is not None
                or not isinstance(positions, list) or not positions
                or any(not isinstance(well, str) or not well.isdecimal() for well in positions)
                or len(positions) != len(set(positions)) or not set(positions) <= set(model.position_ids)):
            raise MethodPreparationError(code, 'Distinct installed tube positions are required')
        return model

    def require_plate(self, configuration, labware, code):
        """Require one operational plate; this does not commission a robot route."""
        if (not isinstance(labware, list) or len(labware) != 1
                or not isinstance(labware[0], str)):
            raise MethodPreparationError(code, 'One existing plate fixture is required')
        placements = HamiltonDeviceLayoutInteractor.project(configuration['layout'])
        placement = placements.get(labware[0], {})
        model = next((m for m in HamiltonLayoutCatalogue.models if m.model_id == placement.get('model')), None)
        if (model is None or model.category != 'labware' or model.geometry is None
                or labware[0] not in configuration['execution']['capacities_uL']):
            raise MethodPreparationError(code, 'One existing plate fixture with a declared capacity is required')
        return placement
