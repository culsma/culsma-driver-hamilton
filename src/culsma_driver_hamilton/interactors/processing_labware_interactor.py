"""Bind processing fixtures to admitted plates, independently of deck format.

The plate has a deck address. An external instrument and its internal storage
are configured by the processing module, not invented as deck occupants here.
"""
from .device_layout_interactor import HamiltonDeviceLayoutInteractor
from ..layout_models import HamiltonLayoutCatalogue
from ..models import MethodPreparationError


class HamiltonProcessingLabwareInteractor:
    def require_tube_positions(self, configuration, labware, positions, code):
        placement = HamiltonDeviceLayoutInteractor.project(configuration['layout']).get(labware, {})
        model = HamiltonDeviceLayoutInteractor.models.get(placement.get('model'))
        if (model is None or model.geometry is not None
                or labware not in configuration['execution']['capacities_uL']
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
