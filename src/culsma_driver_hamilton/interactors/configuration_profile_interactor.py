"""Offline track/carrier/site proposals; never edits or claims to import VENUS LAY bytes."""
from copy import deepcopy
import base64
from hashlib import sha256
import re
from ..models import MethodPreparationError
from ..layout_models import HamiltonLayoutCatalogue
from .layout_proposal_interactor import HamiltonLayoutProposalInteractor
from .system_layout_interactor import HamiltonSystemLayoutInteractor
from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor


class HamiltonConfigurationProfileInteractor:
    schema = 'hamilton_layout_proposal_v1'
    scope = 'Offline proposed placement only; not a VENUS LAY, compiler environment, calibration or physical verification.'

    def __init__(self, exporter=None, importer=None):
        self.exporter, self.importer = exporter, importer
        self.placement = HamiltonLayoutProposalInteractor(self.describe())

    def export_layout(self, configuration):
        if self.exporter is None:
            raise MethodPreparationError('HAM_LAYOUT_DEFINITIONS_UNCONFIGURED', 'Configure a local Hamilton labware directory before native export')
        result = self.exporter.execute(configuration)
        content = self.exporter.archive_bytes(result)
        return {'name': 'hamilton-layout-' + result.configuration_sha256[:12] + '.zip',
                'media_type': 'application/zip', 'encoding': 'base64',
                'content': base64.b64encode(content).decode('ascii'), 'sha256': sha256(content).hexdigest(),
                'configuration_sha256': result.configuration_sha256,
                'vendor_validation': result.vendor_validation, 'physical_execution_supported': False}

    def describe(self):
        variants = {}
        for model, count in [('STAR-54', 54), ('STARlet-30', 30)]:
            variants[model] = {
                'id': model.lower() + '-tracks-v1', 'label': model + ' track deck',
                'presentation': 'tracks', 'position_label': 'Track', 'width': count, 'height': 5,
                'positions': [{'id': str(n), 'label': str(n), 'x': n-1, 'y': 0,
                               'width': 1, 'height': 5, 'accepts': ['carrier']}
                              for n in range(1, count+1)]}
        catalogue = []
        for model in HamiltonLayoutCatalogue.models:
            entry = {'id': model.model_id, 'label': model.label, 'category': model.category}
            if model.category == 'carrier':
                entry.update({'span': model.span,
                              'sites': [str(n) for n in range(1, model.site_count + 1)],
                              'footprints': {str(n): [str(i) for i in range(n, n + model.span)]
                                             for n in range(1, 55)}})
            else:
                entry['parents'] = list(model.parents)
                if model.validation_scope == 'custom_simulation_candidate':
                    entry.update(validation_scope=model.validation_scope, maximum_volume_uL=model.maximum_volume_uL)
            catalogue.append(entry)
        return {
            'label': 'Hamilton · offline layout planning', 'activation_supported': False,
            'system_fixtures': HamiltonSystemLayoutInteractor().describe(),
            'layout_export_supported': self.exporter is not None,
            'layout_import_supported': self.importer is not None,
            'layout_import_extensions': ['.lay'],
            'layout_export_label': 'Export VENUS layout',
            'layout_export_scope': 'Native STAR-54 layout candidate; VENUS validation required. No hardware changes.',
            'template': {'schema': self.schema, 'deck_model': 'STAR-54', 'carriers': {}, 'labware': {}},
            'layout': {'schema': 'culsma_layout_v1', 'revision': 1, 'schematic': True,
                       'selector_path': ['deck_model'], 'variants': variants,
                       'collections': [
                           {'id': 'carriers', 'path': ['carriers'], 'keyed': True, 'editable': True,
                            'category': 'carrier', 'model_field': 'model', 'position_field': 'track'},
                           {'id': 'labware', 'path': ['labware'], 'keyed': True, 'editable': True,
                            'category': 'labware', 'model_field': 'model', 'position_field': 'site',
                            'parent_field': 'carrier'}],
                       'catalogue': catalogue, 'scope': self.scope},
            'fields': [{'path': ['deck_model'], 'label': 'Declared deck model', 'section': 'platform',
                        'options': list(variants)}],
            'validation_scope': self.scope,
        }

    def import_layout(self, content, source_name):
        if self.importer is None:
            raise MethodPreparationError('HAM_LAYOUT_IMPORT_UNAVAILABLE', 'Install the layout import capability')
        return self.importer.execute(content, source_name)

    def place_labware(self, configuration, name, model_id, carrier_id, site):
        """Return a new instance configuration with one checked, unoccupied site.

        Existing native transforms, records and source files remain untouched.
        This is configuration preparation, never device activation or loading.
        """
        if self.exporter is None or configuration.get('schema') != HamiltonLayoutSnapshotInteractor.schema:
            raise MethodPreparationError('HAM_LAYOUT_EDIT_UNSUPPORTED', 'Imported instances and matching definitions required')
        snapshot = HamiltonLayoutSnapshotInteractor(self.exporter.archive, self.exporter.repository)
        objects = snapshot.validate(configuration)
        indexed = {row['id']:row for row in objects}
        parent = indexed.get(carrier_id)
        track = re.fullmatch(r'\d+T-(\d+)', parent['site']) if parent is not None else None
        if (name in indexed or parent is None or parent['category'] != 'carrier' or track is None
                or parent['angle_deg'] != 0 or any(row['parent'] == carrier_id and row['site'] == site for row in objects)):
            raise MethodPreparationError('HAM_LAYOUT_EDIT_SITE_INVALID', 'Unique new labware and an unoccupied track-carrier site required')
        proposal = {'schema':self.schema,'deck_model':configuration['deck_model'],
            'carriers':{carrier_id:{'model':parent['model'],'track':track[1]}},
            'labware':{name:{'model':model_id,'carrier':carrier_id,'site':site}}}
        generated = self.exporter.execute(proposal)
        generated_parent = next(row for row in generated.placements if row.name == carrier_id)
        if list((generated_parent.x_mm, generated_parent.y_mm, generated_parent.z_mm)) != parent['origin_mm']:
            raise MethodPreparationError('HAM_LAYOUT_EDIT_FRAME_UNSUPPORTED', 'Adjusted carrier frame requires explicit geometry support')
        placed = next(row for row in generated.placements if row.name == name)
        raw = next(row.content for row in generated.artifacts if row.name == 'layout_generated.lay')
        generated_fields = self.exporter.archive.definition(raw, 'DECKLAY,ML_STAR')
        prefix = next(f'Labware.{n}.' for n in range(1, int(generated_fields['Labware.Cnt']) + 1)
                      if generated_fields[f'Labware.{n}.Id'] == name)
        value = deepcopy(configuration)
        fields = value['sections'][0]['fields']
        number = int(fields['Labware']['Cnt']) + 1
        fields['Labware'][str(number)] = snapshot.field_tree((key[len(prefix):], data)
            for key, data in generated_fields.items() if key.startswith(prefix))
        fields['Labware']['Cnt'] = str(number)
        layer = next(row for key, row in fields['Layer'].items() if isinstance(row, dict) and row.get('Name') == fields['ActiveLayer'])
        layer_index = int(layer['LabwareCnt']) + 1
        layer.setdefault(str(layer_index), {})['LabwareName'] = name
        layer['LabwareCnt'] = str(layer_index)
        sequence_number = int(fields['Seq']['Cnt']) + 1
        sequence_name = 'seq_' + name
        if any(isinstance(row, dict) and row.get('Name') == sequence_name for row in fields['Seq'].values()):
            raise MethodPreparationError('HAM_LAYOUT_EDIT_SEQUENCE_INVALID', 'Generated sequence identity already exists')
        fields['Seq'][str(sequence_number)] = {'Name':sequence_name, 'ReadOnly':'0', 'Cnt':str(len(placed.positions)),
            'Item':{str(n):{'ObjId':name,'PosId':position} for n, position in enumerate(placed.positions, 1)}}
        fields['Seq']['Cnt'] = str(sequence_number)
        layer_sequence = int(layer['SeqCnt']) + 1
        layer.setdefault(str(layer_sequence), {})['SeqName'] = sequence_name
        layer['SeqCnt'] = str(layer_sequence)
        value['sections'][0].pop('order', None)
        updated, dependencies = snapshot.inspect(value)
        value['definitions'], value['layout'] = dependencies, snapshot.view(updated)
        snapshot.validate(value)
        return value

    def loading_layout(self, configuration):
        """Freeze the editor's declared deck geometry with the run loading plan."""
        if configuration.get('schema') == HamiltonLayoutSnapshotInteractor.schema:
            objects = self.validate_placement(configuration)
            snapshot = HamiltonLayoutSnapshotInteractor(self.exporter.archive, self.exporter.repository)
            return {'definition': snapshot.view(objects), 'configuration': {}}
        definition = deepcopy(self.describe()['layout'])
        selected = configuration['deck_model']
        definition['variants'] = {selected: definition['variants'][selected]}
        used = {item['model'] for group in ('carriers', 'labware') for item in configuration[group].values()}
        definition['catalogue'] = [item for item in definition['catalogue'] if item['id'] in used]
        return {'definition': definition, 'configuration': deepcopy(configuration)}

    def validate(self, configuration):
        issues = []
        try:
            self.validate_placement(deepcopy(configuration))
        except (ValueError, TypeError, KeyError) as error:
            issues.append({'code': 'HAMILTON_LAYOUT_INVALID', 'path': '/', 'message': str(error)})
        scope = ('Imported instance records, references and definition hashes checked; no physical readiness or operation coverage is inferred.'
                 if isinstance(configuration, dict) and configuration.get('schema') == HamiltonLayoutSnapshotInteractor.schema else self.scope)
        return {'valid': not issues, 'diagnostics': issues, 'scope': scope}

    def validate_placement(self, value):
        if isinstance(value, dict) and value.get('schema') == HamiltonLayoutSnapshotInteractor.schema:
            if self.exporter is None:
                raise ValueError('Local definitions are required for imported instance configurations')
            try:
                return HamiltonLayoutSnapshotInteractor(self.exporter.archive, self.exporter.repository).validate(value)
            except MethodPreparationError as error:
                raise ValueError(str(error)) from error
        return self.placement.validate_placement(value)
