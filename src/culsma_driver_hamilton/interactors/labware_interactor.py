"""Driver-owned labware choices and detached placement; never instrument IO."""
from copy import deepcopy
from dataclasses import asdict
import re
from ..layout_models import HamiltonLayoutCatalogue
from .device_setup_interactor import HamiltonDeviceSetupInteractor
from .device_layout_interactor import HamiltonDeviceLayoutInteractor
from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor


class HamiltonDeviceConfigurationProfileInteractor:
    def __init__(self, profile):
        self.profile = profile

    def describe(self):
        return {'label': 'Hamilton device configuration', 'activation_supported': True,
                'fields': [], 'template': {},
                'validation_scope': 'Offline device configuration; no physical loading verification'}

    def validate(self, configuration):
        try:
            HamiltonDeviceSetupInteractor(None, self.profile).validate(deepcopy(configuration))
        except (ValueError, KeyError, TypeError) as error:
            code = getattr(error, 'code', 'HAM_DEVICE_CONFIGURATION_INVALID')
            diagnostic = {'code': code, 'path': '/', 'message': 'Device configuration is not valid'}
            if code == 'HAM_HARDWARE_ENDPOINT_CONFLICT':
                diagnostic.update(path='/processing/hhs/transport_endpoint', message=str(error))
            return {'valid': False, 'diagnostics': [diagnostic], 'scope': 'Offline configuration'}
        return {'valid': True, 'diagnostics': [], 'scope': 'Offline configuration'}

    def program_bindings(self, configuration):
        return deepcopy(configuration['bindings'])


class HamiltonLabwareInteractor:
    """Implements the OS LabwareEditorPort without importing OS implementation."""
    models = {m.model_id: m for m in HamiltonLayoutCatalogue.models}

    def __init__(self, repository, profile):
        self.repository, self.profile = repository, profile

    def read(self, path):
        return HamiltonDeviceSetupInteractor(self.repository, self.profile).execute(path)

    def rows(self, layout):
        if layout['schema'] == HamiltonLayoutSnapshotInteractor.schema:
            return self.profile.validate_placement(layout)
        self.profile.validate_placement(layout)
        return ([{'id': key, 'category': 'carrier', 'model': row['model'], 'site': row['track'], 'parent': 'default'}
                 for key, row in layout['carriers'].items()] +
                [{'id': key, 'category': 'labware', 'model': row['model'], 'site': row['site'], 'parent': row['carrier']}
                 for key, row in layout['labware'].items()])

    def references(self, configuration, identity):
        """Keep execution addresses, stock, tips and motion references authoritative."""
        return any(self.contains_reference(configuration.get(key, {}), identity) for key in
                   ('bindings', 'execution', 'well_positions', 'processing', 'motion', 'hardware_profiles'))

    def contains_reference(self, value, identity):
        if isinstance(value, dict):
            return identity in value or any(self.contains_reference(v, identity) for v in value.values())
        if isinstance(value, list):
            return any(self.contains_reference(v, identity) for v in value)
        return value == identity

    def target_reason(self, layout, parent, occupants, configuration):
        if any(self.contains_reference(configuration.get(key, {}), row['id'])
               for row in occupants for key in ('processing','motion','hardware_profiles')):
            return 'This position is part of a module or transport setup. Update that setup before changing it.'
        return None

    def site_contents(self, rows, parent, site, displayed=()):
        selected={row['id'] for row in rows if row['parent']==parent and row['site']==site} | set(displayed)
        while True:
            expanded=selected | {row['id'] for row in rows if row['parent'] in selected}
            if expanded==selected:return [row for row in rows if row['id'] in selected]
            selected=expanded

    def catalogue(self, path):
        return self.describe(self.read(path))

    def describe(self, configuration):
        from .labware_definition_interactor import HamiltonLabwareDefinitionInteractor
        layout=configuration['layout'];rows=self.rows(layout);targets=[]
        native=layout['schema']==HamiltonLayoutSnapshotInteractor.schema
        reader=HamiltonLabwareDefinitionInteractor(self.profile)
        models=reader.catalogue(layout,rows)
        if not native:models={key:value for key,value in models.items() if key in self.models}
        visual={row['id']:row for row in layout.get('layout',{}).get('diagram',{}).get('scene',{}).get('carriers',[])}
        for parent in rows:
            if parent['category']!='carrier':continue
            if native:
                _,fields,_=reader.definition(parent['definition'])
                sites=[fields[f'Site.{n}.Id'] for n in range(1,reader.snapshot.count(fields,'Site.Cnt')+1)]
            else:
                model=self.models.get(parent['model'])
                if model is None:continue
                sites=[str(n) for n in range(1,model.site_count+1)]
            for site in sites:
                displayed=[row['id'] for row in visual.get(parent['id'],{}).get('placements',[]) if row['site']==site]
                occupants=self.site_contents(rows,parent['id'],site,displayed)
                reason=self.target_reason(layout,parent,occupants,configuration)
                choices=[]
                if not reason:
                    choices=[key for key,model in models.items() if
                        (reader.compatible(parent,site,model) if native else parent['model'] in model['parents'])]
                if native and parent['angle_deg']!=0:choices=[]
                note='Replacement is unavailable for this rotated frame; the position can still be emptied.' if native and parent['angle_deg']!=0 else None
                targets.append({'id':parent['id']+'/'+site,'parent':parent['id'],'site':site,
                    'label':parent['id']+' · site '+site,'occupants':[row['id'] for row in occupants],
                    'reason':reason,'note':note,'models':choices,
                    'suggested_name':self.suggested_name(parent['id'],site,{row['id'] for row in rows})})
        from .carrier_interactor import HamiltonCarrierInteractor
        carriers=HamiltonCarrierInteractor(self).catalogue(configuration)
        from .hardware_resolution_interactor import HamiltonHardwareResolutionInteractor
        resolver = HamiltonHardwareResolutionInteractor()
        refs = {}
        for identity in resolver.profiles.index:
            ref = resolver.profiles.reference(identity)
            profile = resolver.profiles.read(ref)
            model_id = profile.get('model') or profile.get('plate_model')
            refs.setdefault(model_id, []).append(asdict(ref))
        return {'schema':'culsma_labware_catalogue_v1','models':[
            self.model_summary(model, refs.get(model['id'], []))
            for model in models.values()]+carriers['models']+self.support_models(configuration, resolver, refs),
            'targets':targets+carriers['targets'],'scope':'Declared placement only; execution readiness and physical loading are checked separately.'}

    def model_summary(self, model, refs):
        return {**{key:model[key] for key in ('id','label','category','capacity_uL') if key in model},
                'dimensions_mm': model['dimensions_mm'],
                'definition': {'path': model['path'], 'sha256': model['sha256']},
                'hardware_profiles': refs}

    def support_models(self, configuration, resolver, refs):
        mounted = resolver.resolve(configuration)
        result = []
        for model in self.models.values():
            if model.category != 'support':
                continue
            row = {'id': model.model_id, 'label': model.label, 'category': 'support',
                   'hardware_profiles': refs.get(model.model_id, [])}
            if model.definition:
                row['definition'] = {'path': model.definition}
            if mounted and mounted.support_model == model.model_id:
                row['installation'] = resolver.fixture(mounted)
            result.append(row)
        return result

    def suggested_name(self, parent, site, occupied):
        base = ('Labware_' + parent + '_S' + site)[:110]
        name, suffix = base, 1
        while name in occupied:
            name = base + '_' + str(suffix)
            suffix += 1
        return name

    def remove_native(self, layout, identity):
        """Remove one leaf and its dedicated sequences; reject mixed native sequences."""
        value = deepcopy(layout); fields = value['sections'][0]['fields']
        if any(row.get('parent') == identity for row in self.rows(layout)):
            raise ValueError('HAM_LABWARE_HAS_CHILDREN')
        records = fields['Labware']; retained = [records[str(i)] for i in range(1, int(records['Cnt'])+1) if records[str(i)]['Id'] != identity]
        sequences = fields['Seq']; keep = []; removed_names = set()
        for i in range(1, int(sequences['Cnt'])+1):
            row = sequences[str(i)]; refs = {r['ObjId'] for r in row.get('Item', {}).values() if isinstance(r, dict)}
            if identity in refs:
                remaining=[item for item in row.get('Item',{}).values() if isinstance(item,dict) and item.get('ObjId')!=identity]
                if remaining:
                    row=deepcopy(row);row['Cnt']=str(len(remaining));row['Item']={str(n):item for n,item in enumerate(remaining,1)};keep.append(row)
                else:removed_names.add(row['Name'])
            else:
                keep.append(row)
        fields['Labware'] = {'Cnt': str(len(retained)), **{str(i): row for i,row in enumerate(retained, 1)}}
        fields['Seq'] = {'Cnt': str(len(keep)), **{str(i): row for i,row in enumerate(keep, 1)}}
        for layer in fields['Layer'].values():
            if not isinstance(layer, dict):
                continue
            names = [layer[str(i)]['LabwareName'] for i in range(1, int(layer['LabwareCnt'])+1) if layer[str(i)]['LabwareName'] != identity]
            seqs = [layer[str(i)]['SeqName'] for i in range(1, int(layer['SeqCnt'])+1) if layer[str(i)]['SeqName'] not in removed_names]
            for key in list(layer):
                if key.isdigit(): del layer[key]
            for i,name in enumerate(names,1): layer.setdefault(str(i), {})['LabwareName'] = name
            for i,name in enumerate(seqs,1): layer.setdefault(str(i), {})['SeqName'] = name
            layer['LabwareCnt'], layer['SeqCnt'] = str(len(names)), str(len(seqs))
        value['sections'][0].pop('order', None)
        snapshot = HamiltonLayoutSnapshotInteractor(self.profile.exporter.archive, self.profile.exporter.repository)
        objects, definitions = snapshot.inspect(value)
        value['definitions'], value['layout'] = definitions, snapshot.view(objects)
        snapshot.validate(value)
        return value

    def detach_references(self, configuration, identities):
        impact=[]
        bindings=configuration['bindings'];removed=[key for key,value in bindings.items() if value['labware'] in identities]
        for key in removed:del bindings[key]
        if removed:impact.append(f'Remove {len(removed)} program binding(s) to changed labware; remap them before execution.')
        for key,label in [('capacities_uL','liquid capacity'),('well_positions','well mapping')]:
            values=configuration['execution'].get(key,{}) if key=='capacities_uL' else configuration.get(key,{})
            changed=[name for name in identities if name in values]
            for name in changed:del values[name]
            if changed:impact.append('Clear '+label+' for '+', '.join(changed)+'. Configure it before liquid handling.')
        tips=configuration['execution']['tips']
        if tips.get('labware') in identities:
            configuration['execution']['tips']={**tips,'labware':None,'available_positions':[]}
            impact.append('Clear the configured tip source. Transfers remain unavailable until a tip source is configured.')
        return impact

    def configure_known_liquid_labware(self, configuration, name, model_id):
        """A pinned liquid model carries its capacity and canonical well mapping."""
        model = self.models.get(model_id)
        if model is None or model.maximum_volume_uL is None:
            return
        configuration['execution']['capacities_uL'][name] = model.maximum_volume_uL
        mapping = HamiltonDeviceLayoutInteractor.well_mapping(model)
        if not mapping:
            configuration['well_positions'].pop(name, None)
            return
        configuration['well_positions'][name] = mapping

    def prepare(self, path, change):
        if isinstance(change,dict) and change.get('action')=='replace-carrier':
            from .carrier_interactor import HamiltonCarrierInteractor
            return HamiltonCarrierInteractor(self).prepare(path,change)
        configuration=self.read(path)
        if (not isinstance(change,dict) or set(change)-{'action','target','model','name'}
                or change.get('action') not in {'place','replace','remove'}):raise ValueError('HAM_LABWARE_CHANGE_INVALID')
        target=next((row for row in self.describe(configuration)['targets'] if row['id']==change.get('target') and row.get('kind')!='carrier'),None)
        if target is None or target['reason']:raise ValueError('HAM_LABWARE_TARGET_UNAVAILABLE')
        action,occupied=change['action'],target['occupants']
        if (action=='place' and occupied) or (action!='place' and not occupied):raise ValueError('HAM_LABWARE_OCCUPANCY_CHANGED')
        rows=self.rows(configuration['layout']);selected=[row for row in rows if row['id'] in occupied]
        base=next((row for row in selected if row['category']=='labware' and row['parent'] not in occupied),selected[0] if selected else None)
        name=base['id'] if base else change.get('name')
        if not isinstance(name,str) or re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}',name) is None:raise ValueError('HAM_LABWARE_NAME_INVALID')
        if action!='remove' and change.get('model') not in target['models']:raise ValueError('HAM_LABWARE_MODEL_INCOMPATIBLE')
        value=deepcopy(configuration);layout=value['layout'];impact=[]
        unchanged=action=='replace' and len(selected)==1 and selected[0]['model']==change['model']
        if occupied:
            if not unchanged:impact.extend(self.detach_references(value,set(occupied)))
            if layout['schema']==HamiltonLayoutSnapshotInteractor.schema:
                remaining=set(occupied)
                while remaining:
                    leaves=[identity for identity in remaining if not any(row['parent']==identity and row['id'] in remaining for row in rows)]
                    if not leaves:raise ValueError('HAM_LABWARE_HAS_CHILDREN')
                    for identity in leaves:layout=self.remove_native(layout,identity);remaining.remove(identity)
            else:
                for identity in occupied:del layout['labware'][identity]
            if len(occupied)>1:impact.insert(0,'Replace or clear all objects in this position: '+', '.join(occupied)+'.')
        if action!='remove':
            if layout['schema']==HamiltonLayoutSnapshotInteractor.schema:
                from .labware_definition_interactor import HamiltonLabwareDefinitionInteractor
                reader=HamiltonLabwareDefinitionInteractor(self.profile)
                model=reader.catalogue(configuration['layout'],rows)[change['model']]
                parent=next(row for row in rows if row['id']==target['parent'])
                layout=reader.place(layout,name,model,parent,target['site'])
            else:
                if name in layout['labware'] or name in layout['carriers']:raise ValueError('HAM_LABWARE_NAME_CONFLICT')
                layout['labware'][name]={'model':change['model'],'carrier':target['parent'],'site':target['site']}
        value['layout']=layout
        if action!='remove' and not unchanged:
            self.configure_known_liquid_labware(value,name,change['model'])
        HamiltonDeviceSetupInteractor(None,self.profile).validate(value)
        return {'configuration':value,'layout':self.profile.loading_layout(layout),'impact':impact}
