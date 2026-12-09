"""Resolve explicit execution waste settings through the shared platform layout."""
from dataclasses import replace
from hashlib import sha256
import json
from ..layout_models import HamiltonNativeSection
from ..models import MethodArtifact
from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor
from ..models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.models import HamiltonLiquidPosition


class HamiltonBundleLayoutInteractor:
    rack_id = 'culsma_waste'

    def __init__(self, layout):
        self.layout = layout

    def execute(self, configuration, waste, required_positions=()):
        if (not isinstance(waste, dict) or set(waste) != {'model', 'carrier_origin_mm', 'position'}
                or waste['model'] != 'ml_star2_universal_waste_8pos'
                or waste['position'] not in [str(n) for n in range(1, 9)]
                or not isinstance(waste['carrier_origin_mm'], list) or len(waste['carrier_origin_mm']) != 3
                or any(type(n) not in {int, float} for n in waste['carrier_origin_mm'])):
            raise MethodPreparationError('HAM_BUNDLE_WASTE_INVALID', 'Explicit installed waste model, origin and position required')
        candidate = self.layout.execute(configuration, system_origin_mm=waste['carrier_origin_mm'])
        return self.add_execution_sequences(candidate, required_positions)

    def add_execution_sequences(self, candidate, required_positions=None):
        """Declare missing native selections in the execution copy, never move labware.

        Imported LAY sequences may select only a subset of installed tube slots.
        Derive additional selections from the checked native definition positions;
        preserve the stored instance configuration and its original sequences.
        """
        output = {a.name:a for a in candidate.artifacts}
        archive = self.layout.archive
        raw = output['layout_generated.lay'].content
        sections, offset = [], len(archive.header)
        for _ in range(4):
            section, offset = archive.read_section(raw, offset)
            sections.append(section)
        fields = dict(sections[0].fields)
        count = int(fields['Seq.Cnt'])
        names = {fields[f'Seq.{n}.Name'] for n in range(1,count+1)}
        present = {(fields[f'Seq.{n}.Item.{i}.ObjId'],fields[f'Seq.{n}.Item.{i}.PosId'])
                   for n in range(1,count+1) for i in range(1,int(fields[f'Seq.{n}.Cnt'])+1)}
        added = []
        for placement in candidate.placements:
            missing = [p for p in placement.positions if (placement.name,p) not in present
                       and (required_positions is None or (placement.name,p) in required_positions)]
            if not missing:continue
            name = 'culsma_positions_' + placement.name
            while name in names:name += '_'
            names.add(name);count += 1
            prefix = f'Seq.{count}.'
            fields.update({prefix+'Name':name,prefix+'ReadOnly':'0',prefix+'Cnt':str(len(missing))})
            for i,position in enumerate(missing,1):
                fields.update({prefix+f'Item.{i}.ObjId':placement.name,prefix+f'Item.{i}.PosId':position})
            added.append(name)
        if not added:return candidate
        fields['Seq.Cnt'] = str(count)
        layer = next(f'Layer.{n}.' for n in range(1,int(fields['Layer.Cnt'])+1)
                     if fields[f'Layer.{n}.Name']==fields['ActiveLayer'])
        layer_count = int(fields[layer+'SeqCnt'])
        for name in added:
            layer_count += 1
            fields[layer+str(layer_count)+'.SeqName'] = name
        fields[layer+'SeqCnt'] = str(layer_count)
        sections[0] = HamiltonNativeSection(sections[0].name,sections[0].version,tuple(fields.items()))
        raw = archive.wrap(archive.header + b''.join(archive.write_section(s) for s in sections)
                           + HamiltonLayoutSnapshotInteractor.trailer)
        output['layout_generated.lay'] = MethodArtifact('layout_generated.lay','application/octet-stream',raw,sha256(raw).hexdigest())
        manifest = json.loads(output['layout-manifest.json'].content)
        manifest['execution_layout'] = self.layout.execution_layout(candidate.placements,raw)
        manifest['files']['layout_generated.lay'] = sha256(raw).hexdigest()
        manifest['added_execution_sequences'] = added
        body = (json.dumps(manifest,indent=2)+'\n').encode()
        output['layout-manifest.json'] = MethodArtifact('layout-manifest.json','application/json',body,sha256(body).hexdigest())
        return replace(candidate,artifacts=tuple(output.values()))

    def waste_position(self, candidate, waste):
        positions = [item for item in candidate.placements if item.system_owned
                     and item.definition.casefold().endswith('vstarwaste_8pos.rck')]
        if len(positions) != 1 or waste['position'] not in positions[0].positions:
            raise MethodPreparationError('HAM_BUNDLE_WASTE_INVALID', 'Exactly one declared eight-position waste rack required')
        return HamiltonLiquidPosition(positions[0].name, waste['position'])
