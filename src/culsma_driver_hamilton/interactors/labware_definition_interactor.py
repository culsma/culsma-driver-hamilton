"""Configuration-only labware choices from checked local definition files.

Execution capability remains owned by the existing execution catalogue.
"""
from copy import deepcopy
from pathlib import PureWindowsPath
from ..layout_models import HamiltonLayoutCatalogue, HamiltonLayoutPlacement
from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor


class HamiltonLabwareDefinitionInteractor:
    additional_tip_capacities_uL = {
        r'ml_star\stf_l.rck': 300,
        r'ml_star\tip_50ulf_l.rck': 50,
    }
    additional = (
        (r'ML_STAR\HT_L.rck','High-volume tip rack','tips'),
        (r'ML_STAR\ST_L.rck','Standard tip rack','tips'),
        (r'ML_STAR\STF_L.rck','Standard filter tip rack','tips'),
        (r'ML_STAR\TIP_50ul_L.rck','50 µL tip rack','tips'),
        (r'ML_STAR\TIP_50ulF_L.rck','50 µL filter tip rack','tips'),
        (r'NUNC\Nun_100ml_96C_Rgt_L.rck','Nunc 100 mL reagent reservoir','reservoir'),
        (r'NUNC\Nun_300ml_8C_Rgt_L.rck','Nunc 300 mL reagent reservoir','reservoir'),
        (r'Corning-Costar\Cos_96_PCR_L.rck','Corning 96-well PCR plate','plate'),
        (r'Corning-Costar\Cos_96_Fl_L.rck','Corning 96-well flat-bottom plate','plate'),
        (r'Corning-Costar\Cos_96_DW_1mL_L.rck','Corning 96-well 1 mL deep-well plate','plate'),
    )

    def __init__(self, profile):
        if profile.exporter is None:raise ValueError('HAM_LAYOUT_DEFINITIONS_UNCONFIGURED')
        self.profile=profile
        self.definition_cache={}
        self.snapshot=HamiltonLayoutSnapshotInteractor(profile.exporter.archive,profile.exporter.repository)

    def definition(self, path):
        if path not in self.definition_cache:self.definition_cache[path]=self.snapshot.definition(path)
        return self.definition_cache[path]

    def category(self, path, fields):
        properties=self.profile.exporter.native_properties(fields)
        if 'MlStarTipRack' in properties:return 'tips'
        name=PureWindowsPath(path).name.lower()
        return 'reservoir' if any(part in name for part in ('rgt','trough','reservoir')) else 'plate'

    def catalogue(self, layout, rows):
        known_models = {model.model_id: model for model in HamiltonLayoutCatalogue.models}
        known=[(m.model_id,m.definition,m.label,'tips' if m.tip_capacity_uL is not None else 'reservoir' if m.model_id.startswith('RGT_') else 'tube' if m.geometry is None and m.position_ids else 'plate',m.parents) for m in HamiltonLayoutCatalogue.models if m.category=='labware']
        candidates=known+[(PureWindowsPath(path).name,path,label,kind,()) for path,label,kind in self.additional]
        if layout['schema']==HamiltonLayoutSnapshotInteractor.schema:
            candidates += [(row['model'],row['definition'],PureWindowsPath(row['definition']).stem,None,())
                           for row in rows if row['category']=='labware']
        models={}
        for identity,path,label,kind,parents in candidates:
            if identity in models:continue
            try:
                section,fields,dependency=self.definition(path)
                if section!='RECTRACK,default':continue
                positions=self.snapshot.position_ids(section,fields)
                dimensions=[self.snapshot.number(fields,'Dim.Dx'),self.snapshot.number(fields,'Dim.Dy')]
                height = self.snapshot.number(fields, 'Dim.Dz') if 'Dim.Dz' in fields else None
                if not positions or any(v<=0 for v in dimensions):continue
            except ValueError:
                continue
            models[identity]={'id':identity,'label':label,'category':kind or self.category(path,fields),
                'path':path,'fields':fields,'positions':positions,'dimensions':dimensions,'parents':parents,
                'dimensions_mm': {'x': dimensions[0], 'y': dimensions[1], 'z': height},
                'sha256':dependency['sha256']}
            model = known_models.get(identity)
            capacity = ((model.tip_capacity_uL or model.maximum_volume_uL) if model
                        else self.additional_tip_capacities_uL.get(str(PureWindowsPath(path)).casefold()))
            if capacity is not None:
                models[identity]['capacity_uL'] = capacity
        return models

    def compatible(self, parent, site, model):
        # A published parent relation remains authoritative for known adapters.
        if parent['model'] in model['parents']:return True
        _,fields,_=self.definition(parent['definition'])
        count=self.snapshot.count(fields,'Site.Cnt')
        prefix=next((f'Site.{n}.' for n in range(1,count+1) if fields.get(f'Site.{n}.Id')==site),None)
        if prefix is None:return False
        try:support=[self.snapshot.number(fields,prefix+'Dx'),self.snapshot.number(fields,prefix+'Dy')]
        except ValueError:return False
        return all(abs(a-b)<0.05 for a,b in zip(support,model['dimensions']))

    def place(self, layout, name, model, parent, site):
        _,carrier,_=self.definition(parent['definition'])
        count=self.snapshot.count(carrier,'Site.Cnt')
        prefix=next(f'Site.{n}.' for n in range(1,count+1) if carrier.get(f'Site.{n}.Id')==site)
        rack=model['fields'];number=self.snapshot.number
        if parent['angle_deg']!=0:raise ValueError('HAM_LABWARE_ROTATED_FRAME_UNSUPPORTED')
        x=parent['origin_mm'][0]+number(carrier,prefix+'X')+number(rack,'BndryX')
        y=parent['origin_mm'][1]+number(carrier,prefix+'Y')+number(rack,'Dim.Dy')-number(rack,'BndryY')
        z=parent['origin_mm'][2]+number(carrier,prefix+'Z')
        placement=HamiltonLayoutPlacement(name,model['id'],parent['id'],site,x,y,z,model['path'],tuple(model['positions']))
        record=self.snapshot.field_tree(self.profile.exporter.instance_fields(placement,rack).items())
        value=deepcopy(layout);fields=value['sections'][0]['fields']
        index=int(fields['Labware']['Cnt'])+1;fields['Labware'][str(index)]=record;fields['Labware']['Cnt']=str(index)
        layer=next(row for row in fields['Layer'].values() if isinstance(row,dict) and row.get('Name')==fields['ActiveLayer'])
        index=int(layer['LabwareCnt'])+1;layer.setdefault(str(index),{})['LabwareName']=name;layer['LabwareCnt']=str(index)
        sequence_name='seq_'+name
        if any(isinstance(row,dict) and row.get('Name')==sequence_name for row in fields['Seq'].values()):
            raise ValueError('HAM_LAYOUT_EDIT_SEQUENCE_INVALID')
        index=int(fields['Seq']['Cnt'])+1
        fields['Seq'][str(index)]={'Name':sequence_name,'ReadOnly':'0','Cnt':str(len(model['positions'])),
            'Item':{str(n):{'ObjId':name,'PosId':position} for n,position in enumerate(model['positions'],1)}}
        fields['Seq']['Cnt']=str(index)
        index=int(layer['SeqCnt'])+1;layer.setdefault(str(index),{})['SeqName']=sequence_name;layer['SeqCnt']=str(index)
        value['sections'][0].pop('order',None)
        objects,definitions=self.snapshot.inspect(value)
        value['definitions'],value['layout']=definitions,self.snapshot.view(objects)
        self.snapshot.validate(value)
        return value
