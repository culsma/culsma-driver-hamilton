"""Resolve an installed support against an admitted native layout."""
from culsma_driver_hamilton.repositories.handoff_profiles import HandoffProfileRepository
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
from math import isfinite
from hashlib import sha256

from ..hardware_profile_models import HamiltonHardwareProfileRef, HamiltonResolvedPlatePlacement
from ..layout_models import HamiltonLayoutCatalogue
from ..models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.traverse import MountedTravel
from ..labware_profiles.catalogue import LabwareProfiles
from ..repositories.hardware_profiles import FileHamiltonHardwareProfileRepository


class HamiltonHardwareResolutionInteractor:
    def __init__(self, profiles=None, handoff_profiles=None):
        self.handoff_profiles = handoff_profiles if handoff_profiles is not None else HandoffProfileRepository()
        self.profiles = profiles or FileHamiltonHardwareProfileRepository()

    def resolve(self, configuration):
        hardware = configuration.get('hardware_profiles')
        processing = configuration.get('processing')
        magnet = processing.get('magnet') if isinstance(processing, dict) else None
        placement = magnet.get('placement') if isinstance(magnet, dict) else None
        installation_id = placement.get('installation_id') if isinstance(placement, dict) else None
        if hardware is None and installation_id is None:
            return None
        if (not isinstance(hardware, dict) or set(hardware) != {'installations'}
                or not isinstance(installation_id, str) or not installation_id
                or not isinstance(hardware['installations'], dict)
                or set(hardware['installations']) != {installation_id}):
            raise MethodPreparationError('HAM_HARDWARE_INSTALLATION_INVALID', 'Select one configured magnet installation')
        installation = hardware['installations'][installation_id]
        keys = {'revision', 'profile', 'endpoint', 'reference_origins_mm'}
        if (not isinstance(installation, dict) or set(installation) - {'home'} not in (keys | {'plate_lift_mm'}, keys | {'handoff_profile'},
                    keys | {'handoff_profile', 'traverse_profile'})
                or type(installation['revision']) is not int or installation['revision'] < 1
                or not isinstance(installation['endpoint'], str) or not installation['endpoint']
                or ('home' in installation and (not isinstance(installation['home'], str) or not installation['home']))
                or not isinstance(installation['profile'], dict)
                or set(installation['profile']) != {'id', 'revision', 'sha256'}
                or type(installation['profile']['revision']) is not int):
            raise MethodPreparationError('HAM_HARDWARE_INSTALLATION_INVALID', installation_id)
        reference = HamiltonHardwareProfileRef(**installation['profile'])
        support = self.profiles.read(reference)
        models = {m.model_id: m for m in HamiltonLayoutCatalogue.models}
        if support.get('model') not in models or models[support['model']].category != 'support':
            raise MethodPreparationError('HAM_HARDWARE_SUPPORT_UNSUPPORTED', reference.id)
        # Earlier installation snapshots pinned the plate fit through a handling record.
        fit = (self.profiles.read(self.profiles.reference(support['handling'], revision=1))
               if 'plate_model' not in support else support)
        layout = configuration['layout']
        home, endpoint = installation.get('home'), installation['endpoint']
        selection = installation.get('handoff_profile')
        geometry = (self.handoff_profiles.load_geometry(selection, reference)
                    if 'handoff_profile' in installation else None)
        traverse = (self.handoff_profiles.load_traverse(installation['traverse_profile'], selection)
                    if 'traverse_profile' in installation else None)
        if traverse:
            self.profiles.read(traverse.clearance)
            self.profiles.read(traverse.tip)
        lift = geometry.offset_mm[2] if geometry else installation['plate_lift_mm']
        if (layout.get('schema') != 'hamilton_layout_instances_v1'
                or 'diagram' not in layout['layout']
                or configuration.get('execution_strategy') != 'batch'
                or configuration.get('motion') is not None
                or home == endpoint or type(lift) not in (int, float) or not isfinite(lift) or lift <= 0
                or magnet.get('execution') != 'venus_simulation'
                or endpoint in configuration.get('well_positions', {})
                or endpoint in configuration['execution'].get('capacities_uL', {})
                or any(b.get('labware') == endpoint for b in configuration['bindings'].values())):
            raise MethodPreparationError('HAM_HARDWARE_INSTALLATION_INVALID', installation_id)
        rows = {row['id']: row for row in layout['layout']['objects']}
        from .processing_labware_interactor import HamiltonProcessingLabwareInteractor
        compatible = HamiltonProcessingLabwareInteractor().compatible_models(configuration, magnet, 'HAM_HARDWARE_PLATE_UNSUPPORTED')
        if compatible != [fit['plate_model']]:
            raise MethodPreparationError('HAM_HARDWARE_PLATE_UNSUPPORTED', installation_id)
        carriers = {row['id']: row for row in layout['layout']['diagram']['scene']['carriers']}
        carrier_id, site = placement.get('carrier'), placement.get('site')
        if not isinstance(carrier_id, str) or not isinstance(site, str):
            raise MethodPreparationError('HAM_HARDWARE_INSTALLATION_SITE_INVALID', installation_id)
        carrier = carriers.get(carrier_id, {})
        site_objects = [row['id'] for row in carrier.get('placements', []) if row['site'] == site]
        if (not all(name in rows for name in (carrier_id, endpoint))
                or carrier.get('model') != support['carrier_model'] or rows[carrier_id]['angle_deg'] != 0
                or site_objects != [endpoint] or rows[endpoint]['parent'] != 'default'):
            raise MethodPreparationError('HAM_HARDWARE_INSTALLATION_SITE_INVALID',
                'The mounting site must contain only the declared native plate endpoint')
        hhs = processing.get('hhs')
        if any(isinstance(s, dict) and s.get('transport_endpoint') == endpoint
               for s in (hhs if isinstance(hhs, list) else [hhs])):
            raise MethodPreparationError('HAM_HARDWARE_ENDPOINT_CONFLICT',
                f'{endpoint} is reserved by magnet installation {installation_id} and also configured as the HHS transport endpoint')
        base = installation['reference_origins_mm']
        if not isinstance(base, dict) or set(base) not in ({endpoint}, {home, endpoint}):
            raise MethodPreparationError('HAM_HARDWARE_REFERENCE_CHANGED', installation_id)
        # The calibrated landing pose determines the support geometry. A former
        # sample home neither defines that pose nor fixes future source plates.
        for name in (endpoint,):
            row = rows[name]
            point = base[name]
            if (row['model'] != fit['plate_model'] or row['angle_deg'] != 0
                    or not isinstance(point, list) or len(point) != 3
                    or any(type(n) not in (int, float) or not isfinite(n) for n in point)
                    or row['origin_mm'] != point):
                raise MethodPreparationError('HAM_HARDWARE_REFERENCE_CHANGED', name)
        self.require_definition(layout, models[fit['plate_model']].definition, fit['plate_definition_sha256'])
        if geometry:
            origin = geometry.endpoint(base[endpoint])
        else:
            x, y, z = base[endpoint]
            raised_z = float(Decimal(str(z)) + Decimal(str(lift)))
            if not isfinite(raised_z):
                raise MethodPreparationError('HAM_HARDWARE_REFERENCE_CHANGED', endpoint)
            origin = (x, y, raised_z)
        return HamiltonResolvedPlatePlacement(installation_id, installation['revision'], support['model'],
            home, endpoint, carrier_id, site, carrier['first'], origin, reference, fit['plate_model'], rows[endpoint]['angle_deg'],
            geometry.model_id if geometry else None, selection['bundle_sha256'] if geometry else None, traverse)

    def normalize(self, configuration):
        """Retain the calibrated support pose, without a sample-home reference."""
        resolved = self.resolve(configuration)
        result = deepcopy(configuration)
        if resolved is not None:
            installation = result['hardware_profiles']['installations'][resolved.installation_id]
            installation.pop('home', None)
            installation['reference_origins_mm'] = {
                resolved.endpoint: installation['reference_origins_mm'][resolved.endpoint]}
        return result

    def require_definition(self, layout, path, digest):
        if not any(row['path'].casefold() == path.casefold() and LabwareProfiles().matches(path, row['sha256'], digest)
                   for row in layout['definitions']):
            raise MethodPreparationError('HAM_HARDWARE_DEFINITION_CHANGED', path)

    def validate_transfer(self, configuration, container_model, execution):
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        layout = configuration['layout']
        rows = {row['id']: row for row in layout['layout']['objects']}
        racks = {rack for rack, _ in HamiltonTipInventoryInteractor().addresses(execution['tips'])}
        tip_models = {rows.get(rack, {}).get('model') for rack in racks}
        if len(tip_models) != 1 or None in tip_models:
            raise MethodPreparationError('HAM_HARDWARE_TIP_METHOD_UNSUPPORTED', 'Expected one registered tip model')
        channel = execution['channel']
        monitoring = execution['pipetting'].get('monitoring', {})
        tip_model = tip_models.pop()
        from culsma_driver_hamilton.instruments.pipetting.liquid_methods import HamiltonLiquidMethods
        methods = HamiltonLiquidMethods(execution, {rack: rows[rack]['model'] for rack in racks})
        registered_liquid = any(rule['tip_model'] == tip_model
            and rule['liquid_class'] == execution['liquid_class']
            and rule['dispense_mode'] == execution['pipetting']['dispense_mode']
            and rule['liquid_level'] == monitoring.get('liquid_level') for rule in methods.rules)
        # A registered material method changes liquid handling, not the native
        # tip/vessel geometry. Keep channel and monitoring compatibility checks.
        liquid_criteria = {} if registered_liquid else {'liquid_class': execution['liquid_class']}
        try:
            reference = self.profiles.select('tips', model=tip_model,
                container_models=container_model,
                channel_id=channel['id'], channel_index=channel['index'],
                aspiration_monitoring=monitoring.get('aspiration'),
                liquid_level=monitoring.get('liquid_level'), **liquid_criteria)
        except MethodPreparationError as error:
            if error.code != 'HAM_HARDWARE_PROFILE_MATCH_INVALID':
                raise
            raise MethodPreparationError('HAM_HARDWARE_TIP_METHOD_UNSUPPORTED',
                f'Select a registered tip rack, channel, container and method: {error}') from error
        model = next(m for m in HamiltonLayoutCatalogue.models if m.model_id == tip_model)
        self.require_definition(layout, model.definition, self.profiles.read(reference)['definition_sha256'])
        return reference

    def rack_geometry(self, snapshot, path, rack_digest, container_digest):
        """Verify both links of the native rack/container definition pair."""
        rack = snapshot.repository.read(path)
        if not LabwareProfiles().matches(path, sha256(rack).hexdigest(), rack_digest):
            raise MethodPreparationError('HAM_HARDWARE_DEFINITION_CHANGED', path)
        fields = snapshot.archive.definition(rack, 'RECTRACK,default')
        container_path = fields['Cntr.1.file']
        raw = snapshot.repository.read(container_path)
        if not LabwareProfiles().matches(container_path, sha256(raw).hexdigest(), container_digest):
            raise MethodPreparationError('HAM_HARDWARE_DEFINITION_CHANGED', container_path)
        return snapshot.archive.definition(raw, 'CONTAINER,default')

    def mounted_travel(self, resolved, configuration):
        base = configuration['hardware_profiles']['installations'][resolved.installation_id]['reference_origins_mm']
        plate = next(m for m in HamiltonLayoutCatalogue.models if m.model_id == resolved.plate_model)
        height = LabwareProfiles().record(plate.definition)['dimensions_mm'][2]
        return MountedTravel.from_installation(resolved, base[resolved.endpoint][2], height)

    def clearance(self, resolved, on_support, tip_reference, snapshot):
        tip = self.profiles.read(tip_reference)
        model = next(m for m in HamiltonLayoutCatalogue.models if m.model_id == tip['model'])
        geometry = self.rack_geometry(snapshot, model.definition, tip['definition_sha256'],
                                      tip['tip_container_sha256'])
        # Depth identifies the installed tip geometry. VENUS applies its own tool offset.
        tip_depth = float(geometry['Depth'])
        support = resolved.support_model if on_support else 'deck'
        ref = self.profiles.select('clearance', plate_model=resolved.plate_model,
                                   support_model=support, tip_model=tip['model'], native_tip_depth_mm=tip_depth)
        profile = self.profiles.read(ref)
        self.rack_geometry(snapshot, profile['rack_path'], profile['rack_sha256'], profile['container_sha256'])
        motion = {}
        requested = resolved.traverse if on_support else None
        if requested:
            if ref != requested.clearance or tip_reference != requested.tip:
                raise MethodPreparationError('HAM_TRAVERSE_MODEL_MISMATCH',
                    f'{resolved.endpoint}: selected clearance or tip differs from traverse profile')
            motion['pipette_traverse'] = asdict(requested.heights)
        return {**motion, 'profile': asdict(ref), 'tip': asdict(tip_reference),
                'endpoint': resolved.endpoint if on_support else resolved.home,
                'rack_path': profile['rack_path'], 'tip_definition_depth_mm': tip_depth}

    def mounted_layout(self, layout, resolved, snapshot, clearance_by_step=None):
        snapshot.validate(layout)
        result = deepcopy(layout)
        records = result['sections'][0]['fields']['Labware']
        target = next(row for row in records.values() if isinstance(row, dict) and row.get('Id') == resolved.endpoint)
        if target.get('IsCovered') != '0':
            raise MethodPreparationError('HAM_HARDWARE_ENDPOINT_COVERED', resolved.endpoint)
        if resolved.handoff_model_id:
            target['TForm']['3']['X'] = format(resolved.origin_mm[0], '.12g')
            target['TForm']['3']['Y'] = format(resolved.origin_mm[1], '.12g')
        target['ZTrans'] = format(resolved.origin_mm[2], '.12g')
        endpoint_files = {}
        for selected in (clearance_by_step or {}).values():
            path = selected['rack_path']
            for endpoint in selected.get('endpoints', [selected['endpoint']]):
                if endpoint_files.setdefault(endpoint, path) != path:
                    raise MethodPreparationError('HAM_HARDWARE_CLEARANCE_CONFLICT',
                        f'{endpoint} requires incompatible native definitions in the same layout')
        for row in records.values():
            if isinstance(row, dict) and row.get('Id') in endpoint_files:
                row['File'] = endpoint_files[row['Id']]
        # The resolved endpoint is a native free coordinate. Preserve all other
        # instance and sequence records and regenerate the display projection.
        objects, definitions = snapshot.inspect(result)
        result['definitions'], result['layout'] = definitions, snapshot.view(objects)
        snapshot.validate(result)
        return result

    def fixture(self, resolved):
        model = next(m for m in HamiltonLayoutCatalogue.models if m.model_id == resolved.support_model)
        return {'id': resolved.endpoint, 'kind': 'fixture', 'model': model.model_id, 'label': model.label,
                'instructions': 'Confirm the fixed support is installed and the plate landing position is clear.',
                'placement': {'carrier': resolved.carrier, 'site': resolved.site, 'track': resolved.track},
                'plate_origin_mm': list(resolved.origin_mm),
                **({'handoff_profile': {'model_id': resolved.handoff_model_id,
                     'bundle_sha256': resolved.handoff_bundle_sha256}} if resolved.handoff_model_id else {}),
                'installation_id': resolved.installation_id, 'installation_revision': resolved.installation_revision,
                'profile': asdict(resolved.profile)}
