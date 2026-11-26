"""Lossless native instance configurations, distinct from editable track proposals.

Native fields are structured JSON, never a saved LAY path or an executable blob.
The generic view is a checked projection; native records remain authoritative.
"""
from copy import deepcopy
from hashlib import sha256
import json
import math
import re
import struct
from pathlib import PureWindowsPath

from ..layout_models import HamiltonLayoutCatalogue, HamiltonNativeSection
from ..models import MethodPreparationError


class HamiltonLayoutSnapshotInteractor:
    schema = 'hamilton_layout_instances_v1'
    section_versions = {'DECKLAY,ML_STAR': 5, 'DEVICE,ML_STAR': 2,
                        'RESOURCES,default': 1, 'SYSTEM,default': 1}
    trailer = bytes.fromhex('02000000154878506172732c4175646974547261696c44617461'
                            '03000100000001290e53595354454d2c64656661756c74010001000000074d4c5f53544152')

    def __init__(self, archive, repository):
        self.archive, self.repository = archive, repository

    def field_tree(self, fields):
        tree = {}
        for key, value in fields:
            current = tree
            parts = key.split('.')
            for part in parts[:-1]:
                current = current.setdefault(part, {})
                if not isinstance(current, dict):
                    raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_FIELDS', 'Conflicting field hierarchy')
            if parts[-1] in current:
                raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_FIELDS', 'Duplicate field hierarchy')
            current[parts[-1]] = value
        return tree

    def flat_fields(self, tree, prefix='', depth=0):
        if not isinstance(tree, dict) or depth > 12 or len(tree) > 100000:
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_FIELDS', 'Invalid structured native fields')
        result = []
        for key, value in tree.items():
            if not isinstance(key, str) or not key or '.' in key:
                raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_FIELDS', 'Invalid native field component')
            path = prefix + key
            if isinstance(value, dict):
                result.extend(self.flat_fields(value, path + '.', depth + 1))
            elif isinstance(value, str):
                result.append((path, value))
            else:
                raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_FIELDS', 'Native values must be strings')
        if len(result) > 100000:
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_FIELDS', 'Too many native fields')
        return tuple(sorted(result))

    def sections(self, configuration):
        sections = configuration.get('sections')
        if (not isinstance(sections, list) or len(sections) != 4
                or [s.get('name') for s in sections if isinstance(s, dict)] != list(self.section_versions)):
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_SECTIONS', 'Observed four-section layout required')
        result = []
        for section in sections:
            if (set(section) not in ({'name', 'version', 'fields'}, {'name', 'version', 'fields', 'order'})
                    or type(section['version']) is not int
                    or section['version'] != self.section_versions[section['name']]):
                raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_SECTIONS', 'Unsupported native section version')
            fields = self.flat_fields(section['fields'])
            if 'order' in section:
                order = section['order']
                if (not isinstance(order, list) or len(order) != len(fields)
                        or any(not isinstance(key, str) for key in order)
                        or set(order) != {key for key, _ in fields}):
                    raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_FIELDS', 'Invalid native field order')
                values = dict(fields)
                fields = tuple((key, values[key]) for key in order)
            result.append(HamiltonNativeSection(section['name'], section['version'], fields))
        return result

    def from_content(self, content):
        self.archive.validate_checksum(content)
        if content[:8] != self.archive.header:
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_HEADER', 'Observed ML_STAR archive required')
        offset, sections = 8, []
        for _ in range(4):
            section, offset = self.archive.read_section(content, offset)
            record = {'name': section.name, 'version': section.version, 'fields': self.field_tree(section.fields)}
            if list(section.fields) != sorted(section.fields):
                record['order'] = [key for key, _ in section.fields]
            sections.append(record)
        boundary = content.rfind(b'\r\n* $$author=')
        if content[offset:boundary] != self.trailer:
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_TRAILER', 'Unrecognized audit/device trailer')
        configuration = {'schema': self.schema, 'deck_model': 'STAR-54', 'sections': sections,
                         'definitions': [], 'layout': {}}
        objects, dependencies = self.inspect(configuration)
        configuration['definitions'] = dependencies
        configuration['layout'] = self.view(objects)
        # A field not represented in JSON, including ordering/framing, cannot be accepted.
        if self.body(configuration) != content[:boundary]:
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_ROUNDTRIP', 'Structured configuration cannot reproduce native archive')
        self.validate(configuration)
        return configuration, objects

    def number(self, fields, key):
        try:
            value = float(fields[key])
            if not math.isfinite(value):
                raise ValueError()
            return value
        except (KeyError, TypeError, ValueError) as error:
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_GEOMETRY_INVALID', key) from error

    def count(self, fields, key, maximum=10000):
        value = self.number(fields, key)
        if value != int(value) or not 0 <= value <= maximum:
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_COUNT', key)
        return int(value)

    def definition(self, path):
        address = PureWindowsPath(path)
        if address.is_absolute() or address.drive or '..' in address.parts:
            raise MethodPreparationError('HAM_LAYOUT_DEFINITION_PATH', 'Relative installed definition required')
        content = self.repository.read(path)  # Repository confines paths to the configured definition root.
        self.archive.validate_checksum(content)
        offset, matches = 8, []
        count = struct.unpack_from('<I', content, 4)[0]
        if not 1 <= count <= 16:
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_DEFINITION', 'Invalid definition section count')
        for _ in range(count):
            section, offset = self.archive.read_section(content, offset)
            if section.name in {'TEMPLATE,default', 'RECTRACK,default', 'COVER,default'}:
                matches.append(section)
        if len(matches) != 1:
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_DEFINITION', path)
        section = matches[0]
        return section.name, dict(section.fields), {'path': path, 'sha256': sha256(content).hexdigest()}

    def position_ids(self, section, fields):
        if section == 'TEMPLATE,default':
            return []
        if section == 'COVER,default':
            return ['1']
        if (fields.get('IX.First') != '1' or fields.get('IX.Start') != '0'
                or fields.get('IX.Index') not in {'0', '1'} or fields.get('IX.Inc') not in {'0', '1'}):
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_POSITIONS', 'Unsupported native indexing')
        if 'HoleCnt' in fields:
            count = self.count(fields, 'HoleCnt')
            positions = [fields.get(f'{n}.ID') for n in range(1, count + 1)]
        else:
            rows, columns = self.count(fields, 'Rows'), self.count(fields, 'Columns')
            if not 1 <= rows * columns <= 10000:
                raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_POSITIONS', 'Invalid rack geometry')
            if fields.get('IX.Index') == '1' and fields.get('IX.Inc') == '0':
                if rows > 26:
                    raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_POSITIONS', 'Unsupported alphabetic indexing')
                positions = [f'{chr(65+r)}{c}' for c in range(1, columns + 1) for r in range(rows)]
            else:
                positions = [str(n) for n in range(1, rows * columns + 1)]
        if any(not isinstance(p, str) or not p for p in positions) or len(set(positions)) != len(positions):
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_POSITIONS', 'Invalid native position identifiers')
        return positions

    def record_indices(self, fields):
        """Index every numeric record once, including nested sequence items."""
        indexes = {}
        for key in fields:
            parts = key.split('.')
            for n, part in enumerate(parts[:-1]):
                if part.isdecimal():
                    prefix = '.'.join(parts[:n]) + '.'
                    indexes.setdefault(prefix, set()).add(int(part))
        return indexes

    def indexed_records(self, indexes, prefix, count):
        if indexes.get(prefix, set()) != set(range(1, count + 1)):
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_COUNT', prefix + ' records differ from declared count')

    def inspect(self, configuration):
        fields = dict(self.sections(configuration)[0].fields)
        indexes = self.record_indices(fields)
        if fields.get('Deck') != 'ML_STAR2.DCK' or fields.get('Instrument') != 'ML_STAR':
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_DECK_UNSUPPORTED', 'Observed ML_STAR2 frame required')
        definitions, dependencies, objects = {}, [], []
        # Support profiles can reference old native templates whose instance IDs
        # already occur in saved layouts. Preserve their imported model names.
        curated = {model.definition.casefold(): model for model in HamiltonLayoutCatalogue.models
                   if model.category != 'support'}
        count = self.count(fields, 'Labware.Cnt', 4096)
        if count == 0:
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_OBJECTS_INVALID', 'Empty instrument layout')
        self.indexed_records(indexes, 'Labware.', count)
        for index in range(1, count + 1):
            prefix = f'Labware.{index}.'
            path, name = fields.get(prefix + 'File'), fields.get(prefix + 'Id')
            if (not isinstance(path, str) or not isinstance(name, str)
                    or re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}', name) is None
                    or name.lower() in {'default', 'ml_star'}):
                raise MethodPreparationError('HAM_LAYOUT_IMPORT_OBJECTS_INVALID', 'Invalid object identity')
            if path not in definitions:
                section, definition, dependency = self.definition(path)
                definitions[path] = (section, definition)
                dependencies.append(dependency)
            section, definition = definitions[path]
            angle = self.number(fields, prefix + 'Angle')
            if angle not in (0, 180):
                raise MethodPreparationError('HAM_LAYOUT_ANGLE_UNSUPPORTED', 'Observed 0/180 degree instance framing required')
            expected = [1 if angle == 0 else -1, 0, 0, 0, 1 if angle == 0 else -1, 0, None, None, 1]
            actual = [self.number(fields, prefix + f'TForm.{r}.{axis}') for r in (1, 2, 3) for axis in 'XYZ']
            if any(a != e for a, e in zip(actual, expected) if e is not None):
                raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_TRANSFORM', name)
            model = curated.get(path.replace('/', '\\').casefold())
            objects.append({'id': name, 'model': model.model_id if model else path.replace('\\', '/').rsplit('/', 1)[-1],
                'category': 'carrier' if section == 'TEMPLATE,default' else 'cover' if section == 'COVER,default' else 'labware',
                'parent': fields.get(prefix + 'Template', ''), 'site': fields.get(prefix + 'SiteId', ''),
                'origin_mm': [actual[6], actual[7], self.number(fields, prefix + 'ZTrans')],
                'angle_deg': angle, 'definition': path,
                'dimensions_mm': [self.number(definition, 'Dim.Dx'), self.number(definition, 'Dim.Dy')],
                'positions': self.position_ids(section, definition),
                'supported_model': model is not None, 'mapped': True})
        by_id = {item['id']: item for item in objects}
        if len(by_id) != len(objects):
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_OBJECTS_INVALID', 'Duplicate object identity')
        for item in objects:
            parent, visited = item['parent'], {item['id']}
            while parent != 'default':
                if parent not in by_id or parent in visited:
                    raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_PARENT', item['id'])
                visited.add(parent)
                parent = by_id[parent]['parent']
            if item['parent'] != 'default':
                parent_item = by_id[item['parent']]
                parent_section, definition = definitions[parent_item['definition']]
                if parent_section != 'TEMPLATE,default' or item['site'] not in {
                    definition.get(f'Site.{i}.Id') for i in range(1, self.count(definition, 'Site.Cnt') + 1)}:
                    raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_SITE', item['id'])
        sequence_names = set()
        sequence_count = self.count(fields, 'Seq.Cnt', 4096)
        self.indexed_records(indexes, 'Seq.', sequence_count)
        for index in range(1, sequence_count + 1):
            prefix = f'Seq.{index}.'
            name = fields.get(prefix + 'Name')
            if not name or name in sequence_names:
                raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_SEQUENCE', 'Invalid sequence identity')
            sequence_names.add(name)
            item_count = self.count(fields, prefix + 'Cnt')
            self.indexed_records(indexes, prefix + 'Item.', item_count)
            for n in range(1, item_count + 1):
                obj = by_id.get(fields.get(prefix + f'Item.{n}.ObjId'))
                if obj is None or fields.get(prefix + f'Item.{n}.PosId') not in obj['positions']:
                    raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_SEQUENCE', name + ': unresolved object/position')
        return objects, sorted(dependencies, key=lambda item: item['path'])

    def view(self, objects, *, legacy_order=False):
        return {'schema': 'culsma_layout_instances_v1', 'label': 'Imported instrument layout',
                'objects': [{key: deepcopy(value) for key, value in row.items()
                             if key not in {'definition', 'positions', 'supported_model', 'mapped'}} for row in objects],
                'diagram': self.diagram(objects, legacy_order=legacy_order),
                'scope': 'Native instance coordinates and stacked objects preserved; physical loading and calibration are not verified.'}

    def site_order(self, fields, angle_deg=0):
        """Order native site identities rear-to-front, then left-to-right.

        Definition record indices are serialization order, not deck positions.
        Rotation affects the display order only, never the native site address.
        """
        angle = math.radians(angle_deg)
        points = []
        for n in range(1, self.count(fields, 'Site.Cnt') + 1):
            prefix = f'Site.{n}.'
            x, y = self.number(fields, prefix + 'X'), self.number(fields, prefix + 'Y')
            points.append((round(-(x * math.sin(angle) + y * math.cos(angle)), 6),
                           round(x * math.cos(angle) - y * math.sin(angle), 6), fields[prefix + 'Id']))
        return [point[2] for point in sorted(points)]

    def diagram(self, objects, *, legacy_order=False):
        """Project track addresses and native/free placements for a generic UI.

        Coordinate associations affect display only. Native parent/site records
        and execution bindings are never rewritten by this projection.
        """
        carriers, definitions, represented = [], {}, set()
        for row in objects:
            match = re.fullmatch(r'(\d+)T-(\d+)', row['site']) if row['parent'] == 'default' else None
            if not match:
                continue
            span, track = map(int, match.groups())
            if not 1 <= track <= track + span - 1 <= 54:
                continue
            _, fields, _ = self.definition(row['definition'])
            definitions[row['id']] = fields
            sites = ([fields[f'Site.{n}.Id'] for n in range(1, self.count(fields, 'Site.Cnt') + 1)]
                     if row['category'] == 'carrier' else ['1'])
            if row['category'] == 'carrier' and not legacy_order:
                sites = self.site_order(fields, row['angle_deg'])
            placements = [{'id': child['id'], 'site': child['site'], 'model': child['model'], 'association': 'native'}
                          for child in objects if child['parent'] == row['id']]
            if row['category'] != 'carrier':
                placements.append({'id': row['id'], 'site': '1', 'model': row['model'], 'association': 'native'})
            carriers.append({'id': row['id'], 'model': row['model'], 'start': track - 1, 'span': span,
                'first': str(track), 'last': str(track + span - 1), 'sites': sites, 'placements': placements})
            represented.add(row['id'])
            represented.update(item['id'] for item in placements)
        for row in objects:
            if row['id'] in represented or row['category'] == 'carrier' or row['parent'] != 'default':
                continue
            _, rack, _ = self.definition(row['definition'])
            if row['category'] != 'cover' and not {'BndryX', 'BndryY'} <= rack.keys():
                continue  # Keep it in the supplementary view rather than guessing a site.
            matches = []
            for carrier in carriers:
                parent = next(item for item in objects if item['id'] == carrier['id'])
                if parent['category'] != 'carrier':
                    continue
                fields = definitions[parent['id']]
                for n in range(1, self.count(fields, 'Site.Cnt') + 1):
                    prefix = f'Site.{n}.'
                    x = parent['origin_mm'][0] + self.number(fields, prefix + 'X')
                    y = parent['origin_mm'][1] + self.number(fields, prefix + 'Y')
                    if row['category'] != 'cover':
                        x += self.number(rack, 'BndryX')
                        y += self.number(rack, 'Dim.Dy') - self.number(rack, 'BndryY')
                    distance = math.hypot(x - row['origin_mm'][0], y - row['origin_mm'][1])
                    if distance <= 25:
                        matches.append((distance, carrier, fields[prefix + 'Id']))
            if matches:
                _, carrier, site = min(matches, key=lambda item: item[0])
                carrier['placements'].append({'id': row['id'], 'site': site, 'model': row['model'], 'association': 'coordinate'})
                represented.add(row['id'])
        groups = []
        remaining = {row['id'] for row in objects} - represented
        for row in objects:
            if row['id'] not in remaining or row['parent'] != 'default':
                continue
            children = [item['id'] for item in objects if item['parent'] == row['id'] and item['id'] in remaining]
            ids = [row['id'], *children]
            groups.append({'id': row['id'], 'label': row['id'], 'objects': ids})
            remaining.difference_update(ids)
        if remaining:
            groups.append({'id': 'other', 'label': 'Other recorded objects', 'objects': sorted(remaining)})
        return {'schema': 'culsma_layout_diagram_v1',
            'scene': {'label': 'STAR-54 track deck', 'positions': [{'id': str(n), 'label': str(n)} for n in range(1, 55)],
                      'carriers': sorted(carriers, key=lambda item: item['start'])},
            'groups': groups}

    def match_definitions(self, recorded, generated):
        if len(recorded) != len(generated):
            return False
        matches = getattr(self.repository, 'matches', None)
        for expected, actual in zip(recorded, generated):
            if expected['path'] != actual['path']:
                return False
            if expected['sha256'] != actual['sha256'] and not (
                    matches and matches(actual['path'], actual['sha256'], expected['sha256'])):
                return False
        return True

    def validate(self, configuration):
        if (not isinstance(configuration, dict) or set(configuration) != {'schema', 'deck_model', 'sections', 'definitions', 'layout'}
                or configuration['schema'] != self.schema or configuration['deck_model'] != 'STAR-54'
                or len(json.dumps(configuration, allow_nan=False).encode()) > 1024 * 1024):
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_INVALID', 'Invalid instance configuration')
        objects, dependencies = self.inspect(configuration)
        if not self.match_definitions(configuration['definitions'], dependencies):
            raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_DEFINITIONS', 'Installed definitions changed or are not hash-bound')
        expected_view = self.view(objects)
        # Previously saved instance configurations had a coordinate-only view.
        # It remains valid; a new import adds the optional display projection.
        if 'diagram' not in configuration['layout']:
            expected_view.pop('diagram')
        if configuration['layout'] != expected_view:
            # Accept only the exact previous projection, not arbitrary reordered
            # or edited views. Loading projections are regenerated on read.
            if configuration['layout'] != self.view(objects, legacy_order=True):
                raise MethodPreparationError('HAM_LAYOUT_SNAPSHOT_VIEW', 'Display projection differs from native instance records')
        return objects

    def body(self, configuration):
        return self.archive.header + b''.join(self.archive.write_section(section) for section in self.sections(configuration)) + self.trailer

    def content(self, configuration):
        self.validate(configuration)
        return self.archive.wrap(self.body(configuration))
