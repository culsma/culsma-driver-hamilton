"""Offline carrier replacement with bounded native geometry and footprint checks."""
from copy import deepcopy
import re
from .device_setup_interactor import HamiltonDeviceSetupInteractor
from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor


class HamiltonCarrierInteractor:
    def __init__(self, editor):
        self.editor = editor

    def track(self, layout, row):
        if layout['schema'] == HamiltonLayoutSnapshotInteractor.schema:
            match = re.fullmatch(r'\d+T-(\d+)', row['site']) if row['parent'] == 'default' else None
            return int(match[1]) if match else None
        return int(row['site']) if row['category'] == 'carrier' else None

    def children(self, rows, identity):
        return [row for row in rows if row['parent'] == identity]

    def proposal(self, layout, parent, children, model):
        return {'schema':self.editor.profile.schema, 'deck_model':layout['deck_model'],
                'carriers':{parent['id']:{'model':model, 'track':str(self.track(layout,parent))}},
                'labware':{row['id']:{'model':row['model'],'carrier':parent['id'],'site':row['site']} for row in children}}

    def frame_reason(self, configuration, parent, rows):
        layout=configuration['layout']; children=self.children(rows,parent['id'])
        if parent['model'] not in self.editor.models or self.track(layout,parent) is None:
            return 'This rack is outside the editable track-carrier catalogue.'
        if any(self.editor.contains_reference(configuration.get(key,{}),identity)
               for key in ('motion','processing') for identity in [parent['id'],*[row['id'] for row in children]]):
            return 'Used by a module or transport route. Update that route before replacing this rack.'
        if any(row['model'] not in self.editor.models or row['category']!='labware'
               or self.children(rows,row['id']) for row in children):
            return 'Stacked or unlisted labware needs a dedicated layout change before rack replacement.'
        if layout['schema'] == HamiltonLayoutSnapshotInteractor.schema:
            scene=layout['layout'].get('diagram',{}).get('scene',{})
            carrier=next((row for row in scene.get('carriers',[]) if row['id']==parent['id']),{})
            if {row['id'] for row in carrier.get('placements',[])}-{row['id'] for row in children}:
                return 'Coordinate-associated objects occupy this rack. Resolve their native placement first.'
            try:
                old=self.editor.profile.exporter.execute(self.proposal(layout,parent,children,parent['model']))
                indexed={row.name:row for row in old.placements}
                for row in [parent,*children]:
                    generated=indexed[row['id']]
                    if row['angle_deg']!=generated.angle_deg or any(abs(a-b)>1e-6 for a,b in zip(
                            row['origin_mm'],(generated.x_mm,generated.y_mm,generated.z_mm))):
                        return 'Adjusted coordinates or rotation require a dedicated native frame change.'
            except (ValueError,KeyError):
                return 'The current native frame cannot be reproduced by this driver.'
        return None

    def replacement_reason(self, configuration, parent, rows, model):
        layout=configuration['layout']; start=self.track(layout,parent)
        maximum={'STAR-54':54,'STARlet-30':30}[layout['deck_model']]
        if start+model.span-1>maximum:
            return 'The replacement extends beyond the deck.'
        occupied=set(range(start,start+model.span))
        for other in rows:
            if other['id']==parent['id']:
                continue
            track=self.track(layout,other)
            if track is None:
                continue
            if layout['schema']==HamiltonLayoutSnapshotInteractor.schema:
                span=int(other['site'].split('T-')[0])
            else:
                span=self.editor.models[other['model']].span
            if occupied & set(range(track,track+span)):
                return 'Overlaps '+other['id']+'.'
        for child in self.children(rows,parent['id']):
            definition=self.editor.models[child['model']]
            if model.model_id not in definition.parents or child['site'] not in {str(i) for i in range(1,model.site_count+1)}:
                return 'Cannot retain '+child['id']+' at site '+child['site']+'. Remove or reconfigure it first.'
        return None

    def catalogue(self, configuration):
        layout=configuration['layout']; rows=self.editor.rows(layout); targets=[]
        models=[m for m in self.editor.models.values() if m.category=='carrier']
        for parent in rows:
            if parent['category']!='carrier':
                continue
            reason=self.frame_reason(configuration,parent,rows); available=[]; blocked=[]
            for model in models:
                if model.model_id==parent['model']:
                    continue
                problem=reason or self.replacement_reason(configuration,parent,rows,model)
                if problem: blocked.append({'id':model.model_id,'reason':problem})
                else: available.append(model.model_id)
            track=self.track(layout,parent)
            current=self.editor.models.get(parent['model'])
            targets.append({'id':'carrier:'+parent['id'],'kind':'carrier','parent':'deck','site':str(track or 'unmapped'),
                'label':parent['id']+' · track '+str(track or 'unmapped'),'occupants':[parent['id']],
                'current_model':parent['model'],'span':current.span if current else None,
                'contents':[row['id'] for row in self.children(rows,parent['id'])],
                'models':available,'blocked_models':blocked,
                'reason':reason or (None if available else 'No compatible replacement at this track with the current contents.')})
        return {'models':[{'id':m.model_id,'label':m.label,'category':'carrier'} for m in models], 'targets':targets}

    def replace_native(self, layout, parent, rows, model):
        children=self.children(rows,parent['id'])
        generated=self.editor.profile.exporter.execute(self.proposal(layout,parent,children,model))
        snapshot=HamiltonLayoutSnapshotInteractor(self.editor.profile.exporter.archive,self.editor.profile.exporter.repository)
        raw=next(a.content for a in generated.artifacts if a.name=='layout_generated.lay')
        new_fields=self.editor.profile.exporter.archive.definition(raw,'DECKLAY,ML_STAR')
        new_records=snapshot.field_tree(new_fields.items())['Labware']
        identities={parent['id'],*[row['id'] for row in children]}
        generated_by_id={row['Id']:row for row in new_records.values() if isinstance(row,dict) and row.get('Id') in identities}
        value=deepcopy(layout)
        for row in value['sections'][0]['fields']['Labware'].values():
            if isinstance(row,dict) and row.get('Id') in identities:
                incoming=generated_by_id[row['Id']]
                for key in ('File','SiteId','Template','Angle','TForm','ZTrans'):
                    row[key]=deepcopy(incoming[key])
        value['sections'][0].pop('order',None)
        updated,definitions=snapshot.inspect(value)
        value['definitions'],value['layout']=definitions,snapshot.view(updated)
        snapshot.validate(value)
        return value

    def prepare(self, path, change):
        if set(change)!={'action','target','model'} or change['action']!='replace-carrier':
            raise ValueError('HAM_CARRIER_CHANGE_INVALID')
        configuration=self.editor.read(path)
        target=next((t for t in self.catalogue(configuration)['targets'] if t['id']==change['target']),None)
        if target is None or target['reason']:
            raise ValueError('HAM_CARRIER_TARGET_UNAVAILABLE')
        if change['model'] not in target['models']:
            raise ValueError('HAM_CARRIER_MODEL_INCOMPATIBLE')
        value=deepcopy(configuration); layout=value['layout']; identity=target['occupants'][0]
        if layout['schema']==HamiltonLayoutSnapshotInteractor.schema:
            rows=self.editor.rows(layout); parent=next(row for row in rows if row['id']==identity)
            value['layout']=self.replace_native(layout,parent,rows,change['model'])
        else:
            layout['carriers'][identity]['model']=change['model']
        HamiltonDeviceSetupInteractor(None,self.editor.profile).validate(value)
        return {'configuration':value,'layout':self.editor.profile.loading_layout(value['layout'])}
