"""Generate the declared E4/HiG geometry; never load an old LAY as a template."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from culsma_driver_hamilton.layout_models import HamiltonLayoutPlacement
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError


class HamiltonTransportLayoutInteractor:
    rack_id = 'culsma_waste'
    dock_id = 'culsma_hig_bucket0'

    def __init__(self, layout, settings):
        self.layout, self.settings = layout, settings

    def waste_position(self, candidate, waste):
        return self.layout.waste_position(candidate, waste)

    def execute(self, configuration, waste, required_positions=()):
        candidate = self.layout.execute(configuration, waste, required_positions)
        exporter = self.layout.layout
        plate = self.settings['labware']
        found = next(p for p in candidate.placements if p.name == plate)
        if (found.model != 'ABg_96_VB_DWP_2200ul' or found.site != '4'
                or configuration['carriers'][found.parent] != {'model': 'CAR_HHS_3DWP', 'track': '29'}):
            raise MethodPreparationError('HAM_MOTION_GEOMETRY_UNSUPPORTED', 'Only the commissioned E4 fixture is supported')
        # Recorded native origins: rounding and +4.2 mm local E4 adjustment are
        # part of this named route profile, not a general carrier calibration.
        placements = tuple(replace(p, x_mm=691.7, y_mm=152.5, z_mm=182.7) if p.name == plate else p
                           for p in candidate.placements)
        if self.dock_id in {p.name for p in placements}:
            raise MethodPreparationError('HAM_MOTION_DOCK_RESERVED', 'The driver owns the bucket fixture')
        dock = HamiltonLayoutPlacement(self.dock_id, found.model, 'default', '',
            754, 873.5, 248, found.definition, found.positions, True, 180)
        placements += (dock,)
        definitions, _ = exporter.load_definitions(configuration)
        system, _ = exporter.system.load_definitions(exporter)
        definitions.update(system)
        raw = exporter.layout_bytes(placements, definitions)
        output = {a.name: a for a in candidate.artifacts}
        output['layout_generated.lay'] = MethodArtifact('layout_generated.lay', 'application/octet-stream', raw, sha256(raw).hexdigest())
        inspect = exporter.inspection_hsl(placements)
        output['inspect_layout.hsl'] = MethodArtifact('inspect_layout.hsl', 'text/x-hsl', inspect, sha256(inspect).hexdigest())
        manifest = json.loads(output['layout-manifest.json'].content)
        manifest.update(placements=[asdict(p) for p in placements],
            execution_layout=exporter.execution_layout(placements, raw),
            transport_profile=self.settings['profile_id'],
            transport_scope='Simulation candidate; E4 adjustments and CE pose retained from test33; no collision or physical commissioning claim')
        manifest['files'].update({n: a.sha256 for n, a in output.items() if n in manifest['files']})
        body = (json.dumps(manifest, indent=2)+'\n').encode()
        output['layout-manifest.json'] = MethodArtifact('layout-manifest.json', 'application/json', body, sha256(body).hexdigest())
        return replace(candidate, artifacts=tuple(output.values()), placements=placements)
