"""Compile editor placements into a new VENUS layout; never consume a user's LAY."""
from dataclasses import asdict
from hashlib import sha256
import io
import json
import math
import re
import zipfile
import zlib
from ..layout_models import (HamiltonLayoutExport,
                             HamiltonLayoutPlacement, HamiltonNativeSection, HamiltonLayoutCatalogue)
from ..repositories.labware import HamiltonLabwareRepositoryPort
from ..models import MethodArtifact, MethodPreparationError
from .system_layout_interactor import HamiltonSystemLayoutInteractor
from .layout_snapshot_interactor import HamiltonLayoutSnapshotInteractor


class HamiltonLayoutExportInteractor:
    models = {model.model_id: model for model in HamiltonLayoutCatalogue.models}
    definitions = {model.model_id: (model.definition,
        'TEMPLATE,default' if model.category == 'carrier' else 'RECTRACK,default')
        for model in HamiltonLayoutCatalogue.models}

    def __init__(self, repository: HamiltonLabwareRepositoryPort, archive, placement, system=None):
        self.repository, self.archive, self.placement = repository, archive, placement
        self.system = system if system is not None else HamiltonSystemLayoutInteractor()

    def number(self, definition, key) -> float:
        try:
            value = float(definition[key])
            if not math.isfinite(value):
                raise ValueError("Non-finite geometry")
            return value
        except (KeyError, ValueError, TypeError) as error:
            raise MethodPreparationError("HAM_LAYOUT_GEOMETRY_INVALID", key) from error

    def load_definitions(self, configuration):
        models = {i["model"] for collection in ("carriers", "labware")
                  for i in configuration[collection].values()}
        loaded, dependencies = {}, []
        for model in sorted(models):
            path, section = self.definitions[model]
            content = self.repository.read(path)
            loaded[model] = self.archive.definition(content, section)
            dependencies.append({"path": path, "sha256": sha256(content).hexdigest()})
        return loaded, dependencies

    def placements(self, configuration, definitions):
        result, carriers = [], {}
        for name, item in sorted(configuration["carriers"].items()):
            definition = definitions[item["model"]]
            model = self.models[item['model']]
            properties = self.native_properties(definition)
            width = self.number(properties, 'MlStarCarWidthAsT')
            if (width != model.span or self.number(definition, 'Dim.Dx') != model.span * 22.5
                    or self.number(definition, 'Site.Cnt') != model.site_count):
                raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_UNSUPPORTED', 'Carrier definition differs from catalogue')
            self.native_sites(definition, model.site_count)
            # Native ML_STAR2 instances at tracks 4/10/16: X=100/235/370, Y=63, Z=100.
            # This is the VENUS reference frame, not the PLR deck's local frame.
            placement = HamiltonLayoutPlacement(name, item["model"], "default", str(model.span) + "T-" + item["track"],
                32.5 + (int(item["track"]) - 1) * 22.5, 63, 100,
                self.definitions[item["model"]][0])
            carriers[name] = placement
            result.append(placement)
        for name, item in sorted(configuration["labware"].items()):
            parent = carriers[item["carrier"]]
            carrier, rack = definitions[parent.model], definitions[item["model"]]
            site = self.native_sites(carrier, self.models[parent.model].site_count)[item["site"]]
            # VENUS rack origin is its indexed upper-left position. Site coordinates
            # locate the support; their Y direction is opposite screen row numbering.
            x = parent.x_mm + self.number(carrier, site + "X") + self.number(rack, "BndryX")
            y = parent.y_mm + self.number(carrier, site + "Y") + self.number(rack, "Dim.Dy") - self.number(rack, "BndryY")
            z = parent.z_mm + self.number(carrier, site + "Z")
            positions = self.rack_positions(item['model'], rack)
            result.append(HamiltonLayoutPlacement(name, item["model"], parent.name, item["site"],
                x, y, z, self.definitions[item["model"]][0], positions))
        return tuple(result)

    def rack_positions(self, model_id, definition):
        model = self.models[model_id]
        if model_id == 'ABg_96_VB_DWP_2200ul':
            if any(definition.get(k) != v for k, v in
                   {'IX.First': '1', 'IX.Inc': '0', 'IX.Index': '1', 'IX.Start': '0',
                    'Rows': '8', 'Columns': '12'}.items()):
                raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_UNSUPPORTED', 'Unexpected ABgene indexing')
            return tuple(f'{chr(65+r)}{c}' for c in range(1, 13) for r in range(8))
        if any(definition.get(key) != value for key, value in
               {'IX.First': '1', 'IX.Inc': '1', 'IX.Index': '0', 'IX.Start': '0'}.items()):
            raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_UNSUPPORTED', 'Unsupported native indexing')
        if model.geometry is not None:
            rows, columns = self.number(definition, 'Rows'), self.number(definition, 'Columns')
            if (rows, columns) != model.geometry:
                raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_UNSUPPORTED', 'Rack geometry differs from catalogue')
            return tuple(str(n) for n in range(1, int(rows * columns) + 1))
        if not model.position_ids or self.number(definition, 'HoleCnt') != len(model.position_ids):
            raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_UNSUPPORTED', 'Unsupported explicit position geometry')
        positions = tuple(definition.get(f'{n}.ID') for n in range(1, len(model.position_ids) + 1))
        if positions != model.position_ids:
            raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_INVALID', 'Explicit position IDs differ from catalogue')
        for n in range(1, len(positions) + 1):
            self.number(definition, f'{n}.X')
            self.number(definition, f'{n}.Y')
        return positions

    def native_properties(self, definition):
        count = self.number({'count': definition.get('PropertyCnt', '0')}, 'count')
        if count != int(count) or not 0 <= count <= 100:
            raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_INVALID', 'Invalid property count')
        properties = {}
        for index in range(1, int(count) + 1):
            name, value = definition.get(f'Property.{index}'), definition.get(f'PropertyValue.{index}')
            if not name or value is None or name in properties:
                raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_INVALID', 'Missing or duplicate native property')
            properties[name] = value
        return properties

    def native_sites(self, definition, count):
        sites = {}
        for index in range(1, count + 1):
            prefix = f'Site.{index}.'
            site = definition.get(prefix + 'Id')
            if site not in {str(n) for n in range(1, count + 1)} or site in sites:
                raise MethodPreparationError('HAM_LAYOUT_GEOMETRY_INVALID', 'Missing or duplicate native site ID')
            sites[site] = prefix
        return sites

    def execution_layout(self, placements, layout):
        return {'layout': {'name': 'layout_generated.lay', 'sha256': sha256(layout).hexdigest()},
                'layout_objects': [{'labware_id': p.name, 'positions': list(p.positions),
                                    'definition_path': p.definition} for p in placements if p.positions]}

    def placement_document(self, placement):
        value = asdict(placement)
        if placement.angle_deg == 0:
            value.pop('angle_deg')  # Preserve existing commissioned artifact hashes.
        return value

    def instance_fields(self, item, definition):
        carrier = not item.positions
        if item.angle_deg not in (0, 180):
            raise MethodPreparationError('HAM_LAYOUT_ANGLE_UNSUPPORTED', 'Only pinned 0/180 degree framing is supported')
        axis = '1' if item.angle_deg == 0 else '-1'
        fields = {
            "Angle": str(item.angle_deg), "BarcodeCnt": "0",
            "Clsid": "{77DF9B91-671E-4974-8380-38AD0B4E0D86}" if carrier else "{8E1D6C02-F939-11D1-8D14-008029ED67EA}",
            "DefSeqValid": "0" if carrier else "1", "File": item.definition, "Id": item.name,
            "Inst": "", "SiteId": item.site, "Template": item.parent,
            "TForm.1.X": axis, "TForm.1.Y": "0", "TForm.1.Z": "0",
            "TForm.2.X": "0", "TForm.2.Y": axis, "TForm.2.Z": "0",
            "TForm.3.X": format(item.x_mm, ".12g"), "TForm.3.Y": format(item.y_mm, ".12g"),
            "TForm.3.Z": "1", "ZTrans": format(item.z_mm, ".12g"), "ZTransValue": "2" if carrier else "1",
        }
        if not carrier:
            fields["IsCovered"] = "0"
            properties = self.native_properties(definition)
            if properties:
                fields['LwProperties.NumOfProps'] = str(len(properties))
            for index, (name, value) in enumerate(properties.items(), 1):
                fields[f'LwProperties.{index}.Property'] = name
                fields[f'LwProperties.{index}.Value'] = value
        return fields

    def layout_bytes(self, placements, definitions):
        fields = {"ActiveLayer": "Base", "Axis.X": "1", "Axis.Y": "1", "Axis.Z": "1",
            "Deck": "ML_STAR2.DCK", "Instrument": "ML_STAR", "PhoenixVersion": "6.0.2.50007",
            "UseGlobalTpl": "0", "ViewAngle": "0", "dataVersion": "4", "Labware.Cnt": str(len(placements)),
            "Layer.Cnt": "1", "Layer.1.Name": "Base", "Layer.1.Viz": "1",
            "Layer.1.LabwareCnt": str(len(placements))}
        racks = [p for p in placements if p.positions]
        fields.update({"Seq.Cnt": str(len(racks)), "Layer.1.SeqCnt": str(len(racks))})
        for index, placement in enumerate(placements, 1):
            fields.update({f"Labware.{index}.{k}": v for k, v in
                           self.instance_fields(placement, definitions[placement.model]).items()})
            fields[f"Layer.1.{index}.LabwareName"] = placement.name
        for index, placement in enumerate(racks, 1):
            sequence = "seq_" + placement.name
            fields.update({f"Seq.{index}.Name": sequence, f"Seq.{index}.ReadOnly": "0",
                           f"Seq.{index}.Cnt": str(len(placement.positions)), f"Layer.1.{index}.SeqName": sequence})
            for n, position in enumerate(placement.positions, 1):
                fields[f"Seq.{index}.Item.{n}.ObjId"] = placement.name
                fields[f"Seq.{index}.Item.{n}.PosId"] = position
        section = lambda name, version, data: HamiltonNativeSection(name, version, tuple(sorted(data.items())))
        sections = (
            section("DECKLAY,ML_STAR", 5, fields),
            section("DEVICE,ML_STAR", 2, {"ORGX": "0", "ORGY": "0", "ORGZ": "80", "REG": "ML_STAR", "ROT": "0", "TYPE": "1"}),
            section("RESOURCES,default", 1, {"CNT": "1", "1.CAP": "1", "1.COLOR": "16711680", "1.DEV": "1",
                "1.LABWAREID": "", "1.MAPTYPE": "1", "1.RFILE": "", "1.RID": "ML_STAR", "1.RNAME": "Res_ML_STAR", "1.VNAME": "ML_STAR"}),
            section("SYSTEM,default", 1, {"CNT": "0"}),
        )
        raw = self.archive.header + b"".join(self.archive.write_section(s) for s in sections)
        # Observed native archive's empty audit trail and device-name trailer.
        raw += bytes.fromhex("02000000") + self.archive.write_string("HxPars,AuditTrailData")
        raw += bytes.fromhex("0300010000000129") + self.archive.write_string("SYSTEM,default")
        raw += bytes.fromhex("010001000000") + self.archive.write_string("ML_STAR")
        return self.archive.wrap(raw)

    def inspection_hsl(self, placements):
        lines = ["// Layout inspection only. VENUS device lifecycle still requires verified simulation.",
            'global device ML_STAR ("layout_generated.lay", "ML_STAR", hslTrue);',
            '#include "HSLDevLib.hsl"', 'variable x(0), y(0), z(0), angle(0);',
            'namespace _Method { method main() void {', 'Trace("[CULSMA_LAYOUT] BEGIN");']
        for item in placements:
            lines.extend([f'if (DevGetLabwarePosition(ML_STAR, "{item.name}", x, y, z, angle) == 0)',
                f'{{ Trace("[CULSMA_LAYOUT] UNRESOLVED {item.name}"); abort; }}',
                f'Trace("[CULSMA_LAYOUT] ORIGIN {item.name} x=", x, " y=", y, " z=", z, " angle=", angle);'])
        lines.extend(['Trace("[CULSMA_LAYOUT] READ_COMPLETE");', '} }'])
        body = ("\r\n".join(lines) + "\r\n").encode("ascii")
        prefix = b"// $$author=Culsma$$valid=0$$time=2026-10-21 00:00$$checksum="
        footer = prefix + f"{zlib.crc32(body + prefix):08x}".encode() + b"$$length=000$$"
        footer = footer.replace(b"length=000", f"length={len(footer)+2:03d}".encode())
        return body + footer

    def execute(self, configuration, *, system_origin_mm=None) -> HamiltonLayoutExport:
        if isinstance(configuration, dict) and configuration.get('schema') == HamiltonLayoutSnapshotInteractor.schema:
            return self.export_instances(configuration, system_origin_mm=system_origin_mm)
        try:
            self.placement.validate_placement(configuration)
        except (ValueError, TypeError, KeyError) as error:
            raise MethodPreparationError("HAM_LAYOUT_PROPOSAL_INVALID", str(error)) from error
        if configuration["deck_model"] != "STAR-54":
            raise MethodPreparationError("HAM_LAYOUT_NATIVE_DECK_UNSUPPORTED", "Only observed ML_STAR2 / STAR-54 native framing is available")
        names = list(configuration["carriers"]) + list(configuration["labware"])
        if len(set(names)) != len(names) or any(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", n) is None or n.lower() in {"default", "ml_star"} for n in names):
            raise MethodPreparationError("HAM_LAYOUT_NATIVE_ID_INVALID", "Unique native identifiers without hyphens required")
        if self.system.reserved_ids() & {name.lower() for name in names}:
            raise MethodPreparationError('HAM_LAYOUT_SYSTEM_RESERVED_ID', 'Platform fixture identifiers are reserved')
        definitions, dependencies = self.load_definitions(configuration)
        placements = self.placements(configuration, definitions)
        system_definitions, system_dependencies = self.system.load_definitions(self)
        definitions.update(system_definitions)
        dependencies.extend(system_dependencies)
        origin = self.system.profile.carrier_origin_mm if system_origin_mm is None else system_origin_mm
        fixtures = self.system.placements(self, definitions, origin)
        self.system.validate_exclusion(self, placements, fixtures, definitions)
        placements += fixtures
        canonical = json.dumps(configuration, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        fingerprint = sha256(canonical).hexdigest()
        contents = {"layout_generated.lay": self.layout_bytes(placements, definitions),
                    "inspect_layout.hsl": self.inspection_hsl(placements), "configuration.json": canonical + b"\n"}
        manifest = {"schema": "hamilton_layout_export_v1", "configuration_sha256": fingerprint,
            "source": "OS editor configuration; no existing LAY input", "native_deck": "ML_STAR2.DCK",
            "deck_model": configuration["deck_model"], "placements": [self.placement_document(p) for p in placements],
            "system_profile": {**self.system.describe(), 'carrier_origin_mm': list(origin)},
            "execution_layout": self.execution_layout(placements, contents["layout_generated.lay"]),
            "definitions": dependencies, "files": {n: sha256(b).hexdigest() for n, b in contents.items()},
            "vendor_validation": "not_performed", "simulation": "not_run", "physical_execution_supported": False,
            "scope": "Generated native layout candidate, not calibration, collision proof or loaded inventory",
            "external_requirements": ["Installed instrument must match the declared 8-channel / CO-RE 96 universal-waste profile; not auto-detected",
                "Matching installed ML_STAR2.DCK and named labware definitions, including their transitive dependencies",
                "VENUS Deck Layout Editor load/display and sequence validation", "Verified simulator mode before running inspect_layout.hsl"],
            "geometry_basis": "Native track4/10/16 X=100/235/370,Y=63,Z=100; carrier sites and rack boundaries from hashed definitions"}
        contents["layout-manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
        artifacts = tuple(MethodArtifact(n, "application/octet-stream", b, sha256(b).hexdigest()) for n, b in contents.items())
        return HamiltonLayoutExport(artifacts, placements, fingerprint)

    def export_instances(self, configuration, *, system_origin_mm=None):
        snapshot = HamiltonLayoutSnapshotInteractor(self.archive, self.repository)
        objects = snapshot.validate(configuration)
        # Imported instrument fixtures must never be replaced by the proposal's
        # synthetic waste fixtures or moved to a caller-provided default origin.
        if system_origin_mm is not None:
            waste = [row for row in objects if row['definition'].casefold().endswith('vstarwasteblock_config.tml')]
            if len(waste) != 1 or list(system_origin_mm) != waste[0]['origin_mm']:
                raise MethodPreparationError('HAM_LAYOUT_SYSTEM_ORIGIN_MISMATCH', 'Declared waste origin differs from imported instrument')
        placements = tuple(HamiltonLayoutPlacement(row['id'], row['model'], row['parent'], row['site'],
            *row['origin_mm'], row['definition'], tuple(row['positions']),
            row['category'] != 'labware' or '\\core\\' in row['definition'].casefold(), int(row['angle_deg'])) for row in objects)
        canonical = json.dumps(configuration, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        fingerprint = sha256(canonical).hexdigest()
        raw = snapshot.content(configuration)
        contents = {'layout_generated.lay': raw, 'configuration.json': canonical + b'\n',
                    'inspect_layout.hsl': self.inspection_hsl(placements)}
        manifest = {'schema': 'hamilton_layout_export_v1', 'configuration_sha256': fingerprint,
            'source': 'Imported structured native instances; no source LAY path or byte attachment',
            'placements': [self.placement_document(p) for p in placements],
            'definitions': configuration['definitions'], 'execution_layout': self.execution_layout(placements, raw),
            'vendor_validation': 'not_performed', 'physical_execution_supported': False,
            'files': {name: sha256(content).hexdigest() for name, content in contents.items()}}
        contents['layout-manifest.json'] = (json.dumps(manifest, indent=2) + '\n').encode()
        artifacts = tuple(MethodArtifact(name, 'application/octet-stream', content, sha256(content).hexdigest())
                          for name, content in contents.items())
        return HamiltonLayoutExport(artifacts, placements, fingerprint)

    def archive_bytes(self, result: HamiltonLayoutExport) -> bytes:
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            for artifact in result.artifacts:
                info = zipfile.ZipInfo(artifact.name, (2026, 10, 21, 0, 0, 0))
                archive.writestr(info, artifact.content, compress_type=zipfile.ZIP_DEFLATED)
        return stream.getvalue()
