"""Resolve independent device, tip and vessel profiles against installed VENUS geometry."""
from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import AspirationMethodSelector
from .emptying import EmptyingMethods
from copy import deepcopy
from hashlib import sha256

from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import Geometry
from culsma_driver_hamilton.labware_profiles.catalogue import LabwareProfiles
from culsma_driver_hamilton.labware_profiles.aspiration import container_record, vessel_geometry, nozzle_geometry
from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
from culsma_driver_hamilton.hardware_profile_models import HamiltonHardwareProfileRef
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.repositories.hardware_profiles import FileHamiltonHardwareProfileRepository


class AspirationProfiles:
    def __init__(self, configuration, profile, selector=None):
        self.selector = selector if selector is not None else AspirationMethodSelector()
        self.execution = configuration['execution']
        self.emptying = EmptyingMethods(self.execution['pipetting'])
        magnetic = (configuration.get('processing') or {}).get('magnet') or {}
        if magnetic:
            magnetic = HamiltonProcessingLabwareInteractor().resolve(
                configuration, magnetic, 'HAM_MAGNETIC_PLATE_BINDING_REQUIRED')
        self.magnetic_fixed_height = magnetic.get('aspirate_height_mm')
        self.magnetic_sites = magnetic.get('labware', ())
        self.magnet_id = magnetic.get('placement', {}).get('installation_id') or magnetic.get('module_id', 'magnet')
        layout = configuration['layout']
        self.placements = HamiltonDeviceLayoutInteractor.project(layout)
        from culsma_driver_hamilton.instruments.pipetting.liquid_methods import HamiltonLiquidMethods
        self.liquid_methods = HamiltonLiquidMethods(self.execution, {name: p["model"] for name, p in self.placements.items()})
        self.well_positions = configuration.get('well_positions', {})
        self.native_files = {}
        if layout['schema'] == 'hamilton_layout_instances_v1':
            records = layout['sections'][0]['fields']['Labware']
            self.native_files = {row['Id']: row['File'] for index, row in records.items() if index != 'Cnt'}
        self.exporter = profile.exporter
        self.geometry_profiles = LabwareProfiles()
        profiles = FileHamiltonHardwareProfileRepository()
        self.repository = profiles
        installs = (configuration.get('hardware_profiles') or {}).get('installations', {})
        self.support_model = None
        if self.magnet_id in installs:
            ref = HamiltonHardwareProfileRef(**installs[self.magnet_id]['profile'])
            self.support_model = profiles.read(ref)['model']
        self.channels = {}
        self.definitions = {}
        for ref, record in profiles.family_records('aspiration'):
            if record.get('kind') == 'channel':
                if record['channel'] in self.channels:
                    raise MethodPreparationError('HAM_DUPLICATE_ASPIRATION_PROFILE', ref.id)
                self.channels[record['channel']] = record
            else:
                if record['model'] in self.definitions:
                    raise MethodPreparationError('HAM_DUPLICATE_ASPIRATION_PROFILE', ref.id)
                self.definitions[record['model']] = record
        self.tips = {}
        self.capacitive_classes = set()
        for ref, record in profiles.family_records('tips'):
            key = (record['model'], record['channel_id'])
            if record.get('liquid_level') == 'capacitive':
                self.capacitive_classes.add((*key, record['liquid_class']))
            if 'tip_container_sha256' in record:
                description = (record['definition_sha256'], record['tip_container_sha256'])
                if key in self.tips and self.tips[key] != description:
                    raise MethodPreparationError('HAM_DUPLICATE_ASPIRATION_PROFILE', ref.id)
                self.tips[key] = description

    def support_for(self, labware, on_magnet):
        return self.magnet_id if on_magnet and labware in self.magnetic_sites else 'home'

    def resolve(self, labware, tip_rack, channel, liquid_class, support):
        model = self.placements.get(labware, {}).get('model')
        tip_model = self.placements.get(tip_rack, {}).get('model')
        container = self.definitions.get(model)
        channel_profile = self.channels.get(channel)
        tip = self.tips.get((tip_model, channel))
        monitoring = self.execution['pipetting'].get('monitoring') or {}
        if not (container and channel_profile and tip) or monitoring.get('liquid_level') == 'fixed_height':
            return None
        if support not in ('home', self.support_for(labware, True)):
            raise MethodPreparationError('HAM_ASPIRATION_PROFILE_INVALID', f'Unknown support for {labware}: {support}')
        if support != 'home' and self.magnetic_fixed_height is not None:
            return None
        try:
            if self.exporter is None:
                raise ValueError('Installed labware definitions unavailable')
            active_container = container
            definition = None
            if support != 'home' and self.support_model is not None:
                clearance = self.repository.select('clearance', plate_model=model,
                    support_model=self.support_model, tip_model=tip_model)
                active_container = self.repository.read(clearance)
                definition = active_container['rack_path']
            definition = definition or self.native_files.get(labware) or HamiltonDeviceLayoutInteractor.models[model].definition
            tip_path = self.native_files.get(tip_rack) or HamiltonDeviceLayoutInteractor.models[tip_model].definition
            self.geometry_profiles.require_model(definition,
                active_container.get('rack_path', HamiltonDeviceLayoutInteractor.models[model].definition))
            self.geometry_profiles.require_model(tip_path, HamiltonDeviceLayoutInteractor.models[tip_model].definition)
            vessel = vessel_geometry(container_record(self.geometry_profiles, definition),
                                     HamiltonDeviceLayoutInteractor.positions(model))
            nozzle = nozzle_geometry(container_record(self.geometry_profiles, tip_path))
            geometry = Geometry.from_records(vessel, nozzle)
            limits = dict(channel_profile['limits'], fixed={**channel_profile.get('fixed', {}), **container.get('fixed', {})},
                          max_height_mm=str(geometry.wall[-1][0]))
            method = self.emptying.resolve(model, tip_model, liquid_class, support)
            if method is not None:
                limits['emptying'] = method.copy()
            for rule in container.get('emptying_clearance_required', ()):
                if (rule['tip_model'], rule['liquid_class']) == (tip_model, liquid_class):
                    limits['emptying_clearance_required'] = rule['basis']
            if ((tip_model, channel, liquid_class) in self.capacitive_classes
                    or self.liquid_methods.allows_capacitive(tip_rack, liquid_class)):
                limits['capacitive'] = {**channel_profile.get('capacitive', {}), 'follow_depth_mm': monitoring.get(
                    'submerge_depth_mm', channel_profile['default_follow_depth_mm']), **container.get('capacitive', {})}
            evidence = '/'.join([self.repository.index_sha256,
                sha256(self.geometry_profiles.read(definition)).hexdigest(),
                sha256(self.geometry_profiles.read(tip_path)).hexdigest(), support])
            return dict(container=vessel, tip=nozzle, limits=limits, evidence=evidence)
        except (KeyError, TypeError, ArithmeticError, ValueError) as exc:
            raise MethodPreparationError('HAM_ASPIRATION_PROFILE_INVALID', f'{labware}: {exc}') from exc

    def select(self, labware, position, tip_rack, channel, liquid_class, support, before, amount):
        record = self.resolve(labware, tip_rack, channel, liquid_class, support)
        if record is None:
            return None
        if position not in record['container']['positions']:
            raise MethodPreparationError('HAM_ASPIRATION_INPUT_UNKNOWN', f'{labware}/{position}: missing position')
        geometry = Geometry.from_records(record['container'], record['tip'])
        limits = record['limits']
        assessment = (self.selector.assess_detected_source(geometry, limits, record['evidence'], amount) if before is None
                      else self.selector.assess(geometry, limits, before, amount, record['evidence']))
        if assessment.decision is None:
            raise MethodPreparationError('HAM_ASPIRATION_OUTSIDE_RANGE',
                                        f'{labware}/{position}: {before} uL before, {amount} uL requested; '
                                        f'automatic: {assessment.automatic_reason}; fixed: {assessment.fixed_reason}')
        return assessment.decision

    def simulation_rules(self, liquid_positions, racks):
        rules = []
        for labware in liquid_positions:
            for rack in racks:
                for support in dict.fromkeys(('home', self.support_for(labware, True))):
                    for liquid_class in self.liquid_methods.classes_for(rack):
                        record = self.resolve(labware, rack, self.execution['channel']['id'], liquid_class, support)
                        if record:
                            rules.append(dict(deepcopy(record), labware=labware, rack=rack, liquid_class=liquid_class,
                                              mounted=support != 'home'))
        return rules

# Compatibility re-export; production calls the owning class directly.
from .selection import assess_methods, assess_detected_source
