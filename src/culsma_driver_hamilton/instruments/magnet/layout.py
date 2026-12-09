"""Native passive magnet candidate geometry, from a pinned official definition.

The second plate object describes a transport endpoint, not a second loaded plate.
This exporter does not establish physical compatibility or collision clearance.
"""
from dataclasses import asdict, replace
from hashlib import sha256
from culsma_driver_hamilton.labware_profiles.catalogue import LabwareProfiles
import json

from culsma_driver_hamilton.layout_models import HamiltonLayoutPlacement, HamiltonNativeSection
from culsma_driver_hamilton.interactors.layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError


class HamiltonPassiveMagnetLayoutInteractor:
    model = 'Alpaqua_MagEx'
    definition = r'Alpaqua\Alpaqua_MagEx.tml'
    definition_sha256 = '93cdacacadca9317e5dbcd21e9b87a14b317d0df45cb84b20ba5f11dfbe7b478'
    support_id = 'culsma_passive_magnet'
    dock_id = 'culsma_magnet_plate_endpoint'

    def __init__(self, layout):
        self.layout = layout

    def execute(self, configuration, waste, plate_id, carrier_id, site_id, definition_reference=None):
        candidate = self.layout.execute(configuration, waste)
        exporter = self.layout.layout
        native = configuration.get('schema') == HamiltonLayoutSnapshotInteractor.schema
        if native:
            snapshot = HamiltonLayoutSnapshotInteractor(exporter.archive, exporter.repository)
            definitions = {item.model: snapshot.definition(item.definition)[1] for item in candidate.placements}
            dependencies = configuration['definitions']
        else:
            definitions, dependencies = exporter.load_definitions(configuration)
            system, _ = exporter.system.load_definitions(exporter)
            definitions.update(system)
        indexed = {p.name: p for p in candidate.placements}
        plate, carrier = indexed.get(plate_id), indexed.get(carrier_id)
        if (plate is None or carrier is None or carrier.positions
                or plate.model != 'ABg_96_VB_DWP_2200ul'
                or carrier.model != 'CAR_HHS_3DWP' or site_id not in ('1', '2', '3', '4')):
            raise MethodPreparationError('HAM_MAGNETIC_LAYOUT_UNSUPPORTED',
                'Candidate requires an ABgene 2.2 mL plate and a declared CAR_HHS_3DWP site')
        if any(p.parent == carrier_id and p.site == site_id for p in candidate.placements):
            raise MethodPreparationError('HAM_MAGNETIC_SITE_OCCUPIED', 'Magnet support site must be empty')
        if {self.support_id, self.dock_id} & set(indexed):
            raise MethodPreparationError('HAM_MAGNETIC_ID_RESERVED', 'Magnet endpoint identifiers are driver-owned')
        raw = exporter.repository.read(self.definition)
        if not LabwareProfiles().matches(self.definition, sha256(raw).hexdigest(), self.definition_sha256):
            raise MethodPreparationError('HAM_MAGNETIC_DEFINITION_CHANGED', 'Review the official Alpaqua MagEx definition')
        magnet = exporter.archive.definition(raw, 'TEMPLATE,default')
        definitions[self.model] = magnet
        support = definitions[carrier.model]
        site = exporter.native_sites(support, 4)[site_id]
        origin = tuple(value + exporter.number(support, site + axis)
            for value, axis in zip((carrier.x_mm, carrier.y_mm, carrier.z_mm), ('X', 'Y', 'Z')))
        mount = HamiltonLayoutPlacement(self.support_id, self.model, carrier_id, site_id,
            *origin, definition_reference or self.definition, system_owned=True)
        rack = definitions[plate.model]
        dock = replace(plate, name=self.dock_id, parent=self.support_id, site=magnet['Site.1.Id'],
            x_mm=origin[0] + exporter.number(magnet, 'Site.1.X') + exporter.number(rack, 'BndryX'),
            y_mm=origin[1] + exporter.number(magnet, 'Site.1.Y') + exporter.number(rack, 'Dim.Dy') - exporter.number(rack, 'BndryY'),
            z_mm=origin[2] + exporter.number(magnet, 'Site.1.Z'), system_owned=True)
        placements = candidate.placements + (mount, dock)
        if native:
            # Preserve every unrelated native record, sequence and rotated object.
            sections = snapshot.sections(configuration)
            fields = dict(sections[0].fields)
            count = int(fields['Labware.Cnt'])
            for item in (mount, dock):
                count += 1
                fields.update({f'Labware.{count}.' + key: value
                               for key, value in exporter.instance_fields(item, definitions[item.model]).items()})
            fields['Labware.Cnt'] = str(count)
            sections[0] = HamiltonNativeSection(sections[0].name, sections[0].version, tuple(fields.items()))
            layout = exporter.archive.wrap(exporter.archive.header + b''.join(exporter.archive.write_section(s) for s in sections) + snapshot.trailer)
        else:
            layout = exporter.layout_bytes(placements, definitions)
        manifest = {'schema': 'culsma_passive_magnet_candidate_v1',
            'vendor_validation': 'not_performed', 'physical_execution_supported': False,
            'plate_id': plate_id, 'endpoint_alias': self.dock_id,
            'magnet_definition': {'path': self.definition, 'sha256': self.definition_sha256},
            'definition_source': 'Hamilton Support / Hamilton Labware / Alpaqua_MagEx.zip',
            'placements': [asdict(p) for p in placements], 'dependencies': dependencies,
            'loading': 'One sample plate at its home position; empty passive magnet support at the declared site'}
        body = (json.dumps(manifest, indent=2) + '\n').encode()
        artifacts = tuple(a for a in candidate.artifacts if a.name not in
            ('layout_generated.lay', 'layout-manifest.json', 'inspect_layout.hsl')) + (
            MethodArtifact('layout_generated.lay', 'application/octet-stream', layout, sha256(layout).hexdigest()),
            MethodArtifact('magnet-layout.json', 'application/json', body, sha256(body).hexdigest()))
        return replace(candidate, artifacts=artifacts, placements=placements)
