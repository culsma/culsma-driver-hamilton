"""Read native LAY bytes into detached configuration data, without vendor execution."""
from copy import deepcopy
from hashlib import sha256
import math
import re

from ..layout_models import HamiltonLayoutCatalogue
from ..models import MethodPreparationError
from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor


class HamiltonLayoutImportInteractor:
    max_bytes = 1024 * 1024

    def __init__(self, archive, placement, exporter=None):
        self.archive, self.placement, self.exporter = archive, placement, exporter

    def number(self, fields, key):
        try:
            value = float(fields[key])
            if not math.isfinite(value):
                raise ValueError()
            return value
        except (KeyError, TypeError, ValueError) as error:
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_GEOMETRY_INVALID', key) from error

    def objects(self, fields):
        try:
            count = int(fields['Labware.Cnt'])
        except (KeyError, ValueError) as error:
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_OBJECTS_INVALID', 'Missing object count') from error
        if not 0 < count <= 4096:
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_OBJECTS_INVALID', 'Invalid object count')
        objects, seen = [], set()
        models = {model.definition.casefold(): model for model in HamiltonLayoutCatalogue.models}
        for index in range(1, count + 1):
            prefix = f'Labware.{index}.'
            name = fields.get(prefix + 'Id')
            definition = fields.get(prefix + 'File')
            if not name or name in seen or not definition:
                raise MethodPreparationError('HAM_LAYOUT_IMPORT_OBJECTS_INVALID', 'Missing or duplicate object identity')
            seen.add(name)
            model = models.get(definition.replace('/', '\\').casefold())
            objects.append({'id': name, 'model': model.model_id if model else definition.replace('\\', '/').rsplit('/', 1)[-1],
                'category': model.category if model else 'unmapped',
                'parent': fields.get(prefix + 'Template', ''), 'site': fields.get(prefix + 'SiteId', ''),
                'origin_mm': [self.number(fields, prefix + key) for key in ('TForm.3.X', 'TForm.3.Y', 'ZTrans')],
                'angle_deg': self.number(fields, prefix + 'Angle'),
                'supported_model': model is not None})
        return objects

    def candidate(self, objects):
        configuration = {'schema': 'hamilton_layout_proposal_v1', 'deck_model': 'STAR-54', 'carriers': {}, 'labware': {}}
        diagnostics = []
        models = {model.model_id: model for model in HamiltonLayoutCatalogue.models}
        for category in ('carrier', 'labware'):
            collection = 'carriers' if category == 'carrier' else 'labware'
            for item in objects:
                if item['category'] != category:
                    continue
                name = item['id']
                try:
                    if item['angle_deg'] != 0:
                        raise ValueError('Rotation is not represented by the editable configuration')
                    if category == 'carrier':
                        match = re.fullmatch(r'(\d+)T-(\d+)', item['site'])
                        model = models[item['model']]
                        if (item['parent'] != 'default' or not match or int(match[1]) != model.span):
                            raise ValueError('Carrier has no supported track address')
                        track = int(match[2])
                        expected = [32.5 + (track - 1) * 22.5, 63, 100]
                        if any(abs(a-b) > 1e-6 for a,b in zip(item['origin_mm'], expected)):
                            raise ValueError('Carrier origin differs from the supported track frame')
                        value = {'model': item['model'], 'track': str(track)}
                    else:
                        value = {'model': item['model'], 'carrier': item['parent'], 'site': item['site']}
                    configuration[collection][name] = value
                    self.placement.validate_placement(configuration)
                except (ValueError, KeyError) as error:
                    configuration[collection].pop(name, None)
                    diagnostics.append({'code': 'HAM_LAYOUT_IMPORT_PLACEMENT_UNREPRESENTED', 'object_id': name, 'message': str(error)})
        return configuration, diagnostics

    def archive_payload(self, content):
        boundary = content.rfind(b'\r\n* $$author=')
        if boundary < 8:
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_INPUT_INVALID', 'Missing native archive footer')
        return content[:boundary]

    def execute(self, content, source_name):
        if (type(content) is not bytes or not 8 <= len(content) <= self.max_bytes
                or not isinstance(source_name, str) or not 1 <= len(source_name) <= 180
                or '/' in source_name or '\\' in source_name or not source_name.lower().endswith('.lay')):
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_INPUT_INVALID', 'A bounded LAY file and basename are required')
        fields = self.archive.definition(content, 'DECKLAY,ML_STAR')
        if fields.get('Deck') != 'ML_STAR2.DCK' or fields.get('Instrument') != 'ML_STAR':
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_DECK_UNSUPPORTED', 'Only the observed ML_STAR2 native frame is supported')
        objects = self.objects(fields)
        configuration, diagnostics = self.candidate(objects)
        if self.exporter is None:
            diagnostics.append({'code': 'HAM_LAYOUT_IMPORT_DEFINITIONS_REQUIRED', 'object_id': '',
                'message': 'Matching local labware definitions are required for coordinate and field verification'})
        else:
            try:
                generated = self.exporter.execute(configuration)
                raw = next(a.content for a in generated.artifacts if a.name == 'layout_generated.lay')
                expected = self.archive.definition(raw, 'DECKLAY,ML_STAR')
                expected_objects = {row['id']: row for row in self.objects(expected)}
                expected_ids = set(expected_objects)
                for item in objects:
                    name = item['id']
                    if name in expected_ids and item != expected_objects[name]:
                        diagnostics.append({'code': 'HAM_LAYOUT_IMPORT_OBJECT_MISMATCH', 'object_id': name,
                            'message': 'Native placement differs from the configuration regenerated with local definitions'})
                    elif name not in expected_ids:
                        diagnostics.append({'code': 'HAM_LAYOUT_IMPORT_OBJECT_UNREPRESENTED', 'object_id': name,
                            'message': 'Object is retained for review but cannot be regenerated by this configuration profile'})
                changed = sum(fields.get(key) != expected.get(key) for key in fields.keys() | expected.keys())
                if changed:
                    diagnostics.append({'code': 'HAM_LAYOUT_IMPORT_FIELDS_UNREPRESENTED', 'object_id': '',
                        'message': f'{changed} native fields differ after regeneration; includes sequences, properties or transforms'})
                elif self.archive_payload(content) != self.archive_payload(raw):
                    diagnostics.append({'code': 'HAM_LAYOUT_IMPORT_ARCHIVE_UNREPRESENTED', 'object_id': '',
                        'message': 'Additional native sections or archive structure differ after regeneration'})
            except MethodPreparationError as error:
                diagnostics.append({'code': error.code, 'object_id': '', 'message': str(error)})
        if self.exporter is None:
            for item in objects:
                if not item['supported_model']:
                    diagnostics.append({'code': 'HAM_LAYOUT_IMPORT_OBJECT_UNREPRESENTED', 'object_id': item['id'],
                        'message': 'Model is outside the installed conversion catalogue'})
        # Track proposals intentionally cannot express stacked/free-standing instances.
        # Convert those to a separate lossless configuration instead of dropping them
        # or replacing measured instance transforms with catalogue defaults.
        if diagnostics and self.exporter is not None:
            try:
                snapshot = HamiltonLayoutSnapshotInteractor(self.archive, self.exporter.repository)
                configuration, objects = snapshot.from_content(content)
                diagnostics = []
            except (MethodPreparationError, ValueError, TypeError, KeyError) as error:
                diagnostics.append({'code': getattr(error, 'code', 'HAM_LAYOUT_SNAPSHOT_INVALID'),
                    'object_id': '', 'message': str(error)})
        represented = (set(configuration['carriers']) | set(configuration['labware'])
                       if 'carriers' in configuration else {row['id'] for row in objects})
        complete = not diagnostics
        return {'schema': 'culsma_layout_import_v1', 'source': {'name': source_name, 'sha256': sha256(content).hexdigest()},
            'configuration': deepcopy(configuration) if complete else None,
            'candidate_configuration': deepcopy(configuration), 'complete': complete,
            'objects': [{**item, 'mapped': item['id'] in represented} for item in objects],
            'diagnostics': diagnostics, 'activation': 'not_applied', 'physical_observation': False,
            'scope': 'Offline conversion review; no device activation, sensed inventory or physical calibration verification'}
