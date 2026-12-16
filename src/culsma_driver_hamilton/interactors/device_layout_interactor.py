"""Project admitted driver layouts into operational locations without changing geometry."""
from copy import deepcopy
from collections import Counter
import re

from ..layout_models import HamiltonLayoutCatalogue


class HamiltonDeviceLayoutInteractor:
    models = {model.model_id: model for model in HamiltonLayoutCatalogue.models}
    shared_vessels = frozenset(m.model_id for m in HamiltonLayoutCatalogue.models if m.labware_kind == 'reservoir')

    def __init__(self, profile):
        self.profile = profile

    def execute(self, layout):
        self.profile.validate_placement(layout)
        return self.project(layout)

    @classmethod
    def project(cls, layout):
        """Read placements from an already admitted layout, without native I/O."""
        if layout['schema'] == 'hamilton_layout_instances_v1':
            rows = {row['id']: row for row in layout['layout']['objects']}
            result = {}
            for name, row in rows.items():
                model = cls.models.get(row['model'])
                if model is None or model.category != 'labware' or row['category'] != 'labware':
                    continue
                parent = rows.get(row['parent'])
                direct = row['parent'] == 'default'
                match = re.fullmatch(r'\d+T-(\d+)', row['site'] if direct else parent['site']) if direct or parent is not None else None
                result[name] = {'model': row['model'], 'carrier': name if direct else row['parent'], 'site': '1' if direct else row['site'],
                    'track': match[1] if match else '', 'native_origin_mm': deepcopy(row['origin_mm']),
                    'native_angle_deg': row['angle_deg']}
            return result
        return {name: {**deepcopy(item), 'track': layout['carriers'][item['carrier']]['track']}
                for name, item in layout['labware'].items()}

    def geometries(self, layout):
        return {name: self.models[row['model']].geometry for name, row in self.execute(layout).items()
                if self.models[row['model']].geometry is not None}

    def default_liquid_placements(self, layout, placements):
        if layout['schema'] != 'hamilton_layout_instances_v1':
            return placements
        rows = {row['id']: row for row in layout['layout']['objects']}
        occupants = Counter((row['parent'], row['site']) for row in rows.values())
        result = {}
        for name, placement in placements.items():
            row = rows[name]
            model = self.models[placement['model']]
            parent = rows.get(row['parent'])
            # Free coordinates include handoff aliases. Shared sites can contain
            # a stack or a lid. Neither is a default liquid loading location.
            if (placement['track'] and row['angle_deg'] == 0
                    and occupants[row['parent'], row['site']] == 1
                    and (parent is None or parent['model'] in model.parents)):
                result[name] = placement
        return result

    @classmethod
    def positions(cls, model_id):
        model = cls.models[model_id]
        if model_id in cls.shared_vessels:
            return ('1',)
        if model_id == 'ABg_96_VB_DWP_2200ul':
            return tuple(f'{chr(65+r)}{c}' for c in range(1, 13) for r in range(8))
        if model.geometry is not None:
            return tuple(str(n) for n in range(1, model.geometry[0] * model.geometry[1] + 1))
        return model.position_ids

    @classmethod
    def well_mapping(cls, model):
        if model.geometry is None or model.model_id in cls.shared_vessels:
            return {}
        rows, columns = model.geometry
        names = (f'{chr(65 + row)}{column}' for column in range(1, columns + 1) for row in range(rows))
        return dict(zip(names, cls.positions(model.model_id), strict=True))


class HamiltonAddressing:
    """Resolve canonical OS positions and legacy native numeric addresses."""

    @staticmethod
    def native_position(well_positions, labware, well, *, plate_well=False, model=None):
        from ..models import MethodPreparationError
        mapping = (well_positions or {}).get(labware, {})
        if well in mapping:
            return mapping[well]
        # A standalone native bundle can supply a model position directly.
        if not mapping and not plate_well and model is not None:
            if well in HamiltonDeviceLayoutInteractor.positions(model):
                return well
            raise MethodPreparationError('HAM_DEVICE_WELL_MAP_REQUIRED', well)
        if plate_well or not well.isdigit() or mapping:
            raise MethodPreparationError('HAM_DEVICE_WELL_MAP_REQUIRED', well)
        return well

    @classmethod
    def resolve(cls, well_positions, binding, placements=None):
        return cls.native_position(well_positions, binding.labware, binding.well,
                                   model=(placements or {}).get(binding.labware, {}).get('model'),
                                   plate_well=getattr(binding, 'carrier_position', None) is not None)

    @staticmethod
    def liquid_positions(model, mapping):
        """Expose mapped plate wells and native vessel positions, independent of programs."""
        positions = HamiltonDeviceLayoutInteractor.positions(model.model_id)
        if model.labware_kind == 'plate':
            aliases = {native: logical for logical, native in mapping.items()}
            for native in positions:
                if native in aliases:
                    yield aliases[native], 'well'
        elif model.labware_kind in ('tube', 'reservoir'):
            for native in positions:
                yield native, 'tube'


class HamiltonConfiguredLayoutInteractor:
    """Read the configured layout without creating a backend or instrument session."""
    def __init__(self, repository, profile):
        self.repository, self.profile = repository, profile

    def execute(self, path):
        configuration = self.repository.read(path)
        if configuration.get('schema') != 'culsma_hamilton_device_v1':
            raise ValueError('HAM_DEVICE_CONFIGURATION_INVALID')
        return self.profile.loading_layout(configuration['layout'])
