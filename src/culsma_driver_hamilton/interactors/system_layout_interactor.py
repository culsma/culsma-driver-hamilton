"""Driver-owned default waste facilities, resolved from installed definitions."""
from dataclasses import asdict
from hashlib import sha256

from ..layout_models import HamiltonLayoutPlacement, HamiltonSystemLayoutProfile
from ..models import MethodPreparationError


class HamiltonSystemLayoutInteractor:
    profile = HamiltonSystemLayoutProfile()
    definitions = {
        'fixed_waste_carrier': (r'ML_STAR\CORE\VStarWasteBlock_Config.tml', 'TEMPLATE,default'),
        'fixed_waste_rack': (r'ML_STAR\CORE\VStarWaste_8Pos.rck', 'RECTRACK,default'),
        'fixed_core96_waste_rack': (r'ML_STAR\CORE\StarPlusCore96Waste.rck', 'RECTRACK,default'),
    }

    def describe(self):
        return {**asdict(self.profile), 'editable': False, 'detected_from_hardware': False,
                'scope': 'Declared 8-channel / CO-RE 96 universal-waste profile; onsite matching required'}

    def reserved_ids(self):
        return {self.profile.carrier_id, self.profile.channel_waste_id, self.profile.core96_waste_id}

    def load_definitions(self, layout):
        definitions, dependencies = {}, []
        for model, (path, section) in self.definitions.items():
            content = layout.repository.read(path)
            definitions[model] = layout.archive.definition(content, section)
            dependencies.append({'path': path, 'sha256': sha256(content).hexdigest()})
        return definitions, dependencies

    def site_prefix(self, layout, carrier, site_id):
        count = layout.number(carrier, 'Site.Cnt')
        if count != int(count) or not 1 <= count <= 100:
            raise MethodPreparationError('HAM_LAYOUT_SYSTEM_INVALID', 'Invalid system carrier sites')
        ids = [carrier.get(f'Site.{n}.Id') for n in range(1, int(count) + 1)]
        if None in ids or len(set(ids)) != len(ids) or site_id not in ids:
            raise MethodPreparationError('HAM_LAYOUT_SYSTEM_INVALID', 'Missing or duplicate system site ID')
        return f'Site.{ids.index(site_id) + 1}.'

    def placements(self, layout, definitions, origin_mm):
        if (not isinstance(origin_mm, (tuple, list)) or len(origin_mm) != 3
                or any(type(n) not in (int, float) for n in origin_mm)):
            raise MethodPreparationError('HAM_LAYOUT_SYSTEM_INVALID', 'Three finite system origin coordinates required')
        origin = tuple(layout.number({'coordinate': n}, 'coordinate') for n in origin_mm)
        carrier = definitions['fixed_waste_carrier']
        result = [HamiltonLayoutPlacement(self.profile.carrier_id, 'fixed_waste_carrier', 'default',
            'UniversalWaste', *origin, self.definitions['fixed_waste_carrier'][0], system_owned=True)]
        for model, name, site_id, geometry, marker in (
            ('fixed_waste_rack', self.profile.channel_waste_id, '10', (8, 1), 'MlStarIsWasteRack'),
            ('fixed_core96_waste_rack', self.profile.core96_waste_id, '3', (8, 12), 'MlStarIsCore96WasteRack'),
        ):
            rack = definitions[model]
            properties = layout.native_properties(rack)
            if (properties.get('MlStarIsDefaultWasteRack') != '1' or properties.get(marker) != '1'
                    or (rack.get('Rows'), rack.get('Columns')) != tuple(map(str, geometry))
                    or any(rack.get(k) != v for k, v in
                        {'IX.First': '1', 'IX.Inc': '1', 'IX.Index': '0', 'IX.Start': '0'}.items())):
                raise MethodPreparationError('HAM_LAYOUT_SYSTEM_INVALID', 'Default waste identity or geometry differs from profile')
            site = self.site_prefix(layout, carrier, site_id)
            result.append(HamiltonLayoutPlacement(name, model, self.profile.carrier_id, site_id,
                origin[0] + layout.number(carrier, site + 'X') + layout.number(rack, 'BndryX'),
                origin[1] + layout.number(carrier, site + 'Y') + layout.number(rack, 'Dim.Dy') - layout.number(rack, 'BndryY'),
                origin[2] + layout.number(carrier, site + 'Z'), self.definitions[model][0],
                tuple(str(n) for n in range(1, geometry[0] * geometry[1] + 1)), system_owned=True))
        return tuple(result)

    def bounds(self, layout, placement, definition):
        x, y = placement.x_mm, placement.y_mm
        if placement.positions:
            x -= layout.number(definition, 'BndryX')
            y += layout.number(definition, 'BndryY') - layout.number(definition, 'Dim.Dy')
        dx, dy = layout.number(definition, 'Dim.Dx'), layout.number(definition, 'Dim.Dy')
        if dx <= 0 or dy <= 0:
            raise MethodPreparationError('HAM_LAYOUT_SYSTEM_INVALID', 'Positive fixture dimensions required')
        return x, y, x + dx, y + dy

    def validate_exclusion(self, layout, users, fixtures, definitions):
        # Conservative XY exclusion only; this does not establish 3D collision safety.
        reserved = [(fixture.name, self.bounds(layout, fixture, definitions[fixture.model])) for fixture in fixtures]
        for user in users:
            left = self.bounds(layout, user, definitions[user.model])
            for name, right in reserved:
                if max(left[0], right[0]) < min(left[2], right[2]) and max(left[1], right[1]) < min(left[3], right[3]):
                    raise MethodPreparationError('HAM_LAYOUT_SYSTEM_OVERLAP', user.name + ' overlaps ' + name)
