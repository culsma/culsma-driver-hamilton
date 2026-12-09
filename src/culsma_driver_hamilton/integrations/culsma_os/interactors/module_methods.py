"""Offline magnetic/pipetting profile validation against a pinned station snapshot.

No Agent, simulator execution or device connection occurs.
Imported layouts may read local vendor definitions for offline geometry checks.
Only candidate configuration is prepared. The live execution path does not yet
consume ResolvedModuleMethod; this is not physical validation or commissioning.
"""
from copy import deepcopy
from math import isfinite

from culsma_os.device_manager.instruments.models import (
    InstrumentModule, MethodDefinition, ModuleProfileDraft, ModuleProfileRevision,
    MethodResolutionRequest, ResolvedModuleMethod, ProfileValidation, ModuleProfileError, TranslatedInstrumentMethod,
)
from culsma_os.device_manager.instruments.values import plain_value
from culsma_os.device_manager.instruments.applicability import ProfileApplicabilityInteractor
from culsma_os.device_manager.instruments.pipetting.profile_parameters import PipettingParameters
from culsma_driver_hamilton.instruments.magnet.interactors import HamiltonMagneticConfigurationInteractor
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
from culsma_driver_hamilton.instruments.plate_transport.interactors import HamiltonMotionConfigurationInteractor


class HamiltonModuleMethodInteractor:
    definition_revision = '1'

    def __init__(self, configuration, configuration_revision, layout_revision, layout_profile=None):
        from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
        from culsma_driver_hamilton.interactors.configuration_profile_interactor import HamiltonConfigurationProfileInteractor
        self.device_layout = HamiltonDeviceLayoutInteractor(layout_profile or HamiltonConfigurationProfileInteractor())
        self.configuration = deepcopy(configuration)
        self.configuration_revision = configuration_revision
        self.layout_revision = layout_revision
        self.magnet_rules = HamiltonMagneticConfigurationInteractor()
        self.magnet_settings = self.magnet_rules.validate(self.configuration)
        self.processing_rules = HamiltonProcessingConfigurationInteractor()
        self.processing_rules.validate(self.configuration)
        self.motion_rules = HamiltonMotionConfigurationInteractor()
        self.motion_settings = self.motion_rules.validate(self.configuration)
        if self.magnet_settings is not None and self.magnet_settings['module_id'] == self.configuration['execution']['channel']['id']:
            raise ModuleProfileError('HAM_MODULE_ID_CONFLICT')

    def list_instrument_modules(self, device_id):
        if device_id != self.configuration['device_id']:
            raise ModuleProfileError('PROFILE_DEVICE_MISMATCH')
        shared = (device_id + ':pipettor',)
        modules = []
        if self.magnet_settings is not None:
            modules.append(InstrumentModule(device_id, self.magnet_settings['module_id'], 'magnet',
                'hamilton', self.configuration_revision, shared))
        modules.append(InstrumentModule(device_id, self.configuration['execution']['channel']['id'],
            'pipetting', 'hamilton', self.configuration_revision, shared))
        for kind, key in (('centrifuge', 'centrifuge'), ('temperature', 'hhs'),
                          ('shaker', 'hhs'), ('incubator', 'cytomat')):
            settings = self.configuration.get('processing', {}).get(key)
            for settings in (settings if isinstance(settings, list) else [settings]) if settings is not None else ():
                # A heater/shaker has two method facets sharing one physical resource.
                physical = settings['module_id']
                logical = physical + ':' + kind if key == 'hhs' else physical
                modules.append(InstrumentModule(device_id, logical, kind, 'hamilton',
                    self.configuration_revision, (*shared, device_id + ':module:' + physical)))
        if self.motion_settings is not None:
            modules.append(InstrumentModule(device_id, 'plate_transport', 'plate_transport', 'hamilton',
                self.configuration_revision, (*shared, device_id + ':gripper')))
        if len({m.module_id for m in modules}) != len(modules):
            raise ModuleProfileError('HAM_MODULE_ID_CONFLICT')
        return tuple(modules)

    def list_method_definitions(self, module):
        if module not in self.list_instrument_modules(module.device_id):
            raise ModuleProfileError('PROFILE_MODULE_STALE')
        if module.kind == 'magnet':
            method_id, label = 'passive_magnet', 'Configured passive magnetic rack'
            schema = {'type': 'object', 'additionalProperties': False,
                'required': [],
                'properties': {'labware': {'type': 'array', 'items': {'type': 'string'},
                                           'deprecated': True}}}
        elif module.kind == 'pipetting':
            method_id, label = 'fixed_height_pipetting', 'Fixed-height pipetting'
            schema = {'type': 'object', 'additionalProperties': False,
                'required': ['aspiration_height_mm', 'dispense_height_mm', 'liquid_class'],
                'properties': {
                    'aspiration_height_mm': {'type': 'number', 'minimum': 0, 'unit': 'mm',
                        'default': self.configuration['execution']['pipetting']['aspiration_height_mm']},
                    'dispense_height_mm': {'type': 'number', 'minimum': 0, 'unit': 'mm',
                        'default': self.configuration['execution']['pipetting']['dispense_height_mm']},
                    'liquid_class': {'const': self.configuration['execution']['liquid_class']}}}
        else:
            parameters = self.default_profile_parameters(module)
            method_id, label = 'configured_' + module.kind, 'Configured ' + module.kind
            properties = {}
            if module.kind == 'centrifuge':
                properties = {key: {'type': 'number', 'minimum': 1, 'maximum': 100, 'default': value}
                              for key, value in parameters.items()}
            elif module.kind == 'incubator':
                properties = {'environment': {'type': 'object', 'additionalProperties': False,
                    'required': list(parameters['environment']), 'properties': {
                        key: {'type': 'number', 'minimum': 0, 'maximum': 100, 'default': value}
                        for key, value in parameters['environment'].items()}}}
            elif module.kind == 'plate_transport':
                properties = {'profile_id': {'const': parameters['profile_id']}}
            schema = {'type': 'object', 'additionalProperties': False,
                'required': list(parameters), 'properties': properties}
        definitions = (MethodDefinition(module, method_id, self.definition_revision, label, schema),)
        if module.kind == 'pipetting':
            # Portable OS contract; native liquid class remains station-owned.
            generic = {'type': 'object', 'additionalProperties': False,
                'required': ['aspiration_height_mm', 'dispense_height_mm'],
                'properties': {name: schema['properties'][name] for name in
                    ('aspiration_height_mm', 'dispense_height_mm')}}
            definitions += (MethodDefinition(module, 'positioned_pipetting', self.definition_revision,
                'Positioned pipetting with configured liquid class', generic),)
        return definitions

    def default_profile_parameters(self, module):
        if module.kind == 'centrifuge':
            settings = self.configuration['processing']['centrifuge']
            return {key: settings[key] for key in ('acceleration_percent', 'deceleration_percent')}
        if module.kind == 'incubator':
            return {'environment': deepcopy(self.configuration['processing']['cytomat']['environment'])}
        if module.kind == 'plate_transport':
            return {'profile_id': self.motion_settings['profile_id']}
        return {}


    def validate_parameters(self, module, method_id, revision, parameters):
        definitions = [d for d in self.list_method_definitions(module) if d.method_id == method_id]
        if len(definitions) != 1 or revision != definitions[0].definition_revision:
            raise ModuleProfileError('PROFILE_DEFINITION_STALE')
        if module.kind == 'magnet':
            legacy = plain_value(parameters.get('labware', []))
            if (set(parameters) - {'labware'} or not isinstance(legacy, list)
                    or any(not isinstance(name, str) or not name for name in legacy)):
                raise ModuleProfileError('HAM_MODULE_MAGNET_PARAMETERS_INVALID')
        elif module.kind == 'pipetting' and method_id == 'positioned_pipetting':
            self.translate_pipetting_parameters(parameters)
        elif module.kind == 'pipetting':
            if set(parameters) != {'aspiration_height_mm', 'dispense_height_mm', 'liquid_class'}:
                raise ModuleProfileError('HAM_MODULE_PIPETTING_PARAMETERS_INVALID')
            for key in ('aspiration_height_mm', 'dispense_height_mm'):
                value = parameters[key]
                if type(value) not in (float, int) or not isfinite(value) or value < 0:
                    raise ModuleProfileError('HAM_PROFILE_HEIGHT_INVALID')
            # A liquid class name is not an arbitrary speed setting. This first
            # integration exposes only the station's already configured class.
            if parameters['liquid_class'] != self.configuration['execution']['liquid_class']:
                raise ModuleProfileError('HAM_MODULE_LIQUID_CLASS_UNSUPPORTED')
        else:
            self.validate_instrument_parameters(module, parameters)

    def translate_pipetting_parameters(self, parameters):
        portable = PipettingParameters.from_parameters(parameters)
        if portable.aspiration_flow_rate_uL_s is not None or portable.dispense_flow_rate_uL_s is not None:
            raise ModuleProfileError('HAM_PROFILE_FLOW_RATE_UNSUPPORTED')
        if set(parameters) - {'aspiration_height_mm', 'dispense_height_mm'}:
            raise ModuleProfileError('HAM_PROFILE_PARAMETER_UNSUPPORTED')
        return {'aspiration_height_mm': portable.aspiration_height_mm,
                'dispense_height_mm': portable.dispense_height_mm,
                'liquid_class': self.configuration['execution']['liquid_class']}

    def effective_pipetting_parameters(self, profile):
        if profile.method_id == 'positioned_pipetting':
            return self.translate_pipetting_parameters(profile.parameters)
        return plain_value(profile.parameters)

    def validate_instrument_parameters(self, module, parameters):
        expected = self.default_profile_parameters(module)
        if set(parameters) != set(expected):
            raise ModuleProfileError('HAM_MODULE_PARAMETERS_INVALID')
        candidate = deepcopy(self.configuration)
        if module.kind == 'centrifuge':
            candidate['processing']['centrifuge'].update(plain_value(parameters))
        elif module.kind == 'incubator':
            candidate['processing']['cytomat']['environment'] = plain_value(parameters['environment'])
        elif module.kind == 'plate_transport' and parameters['profile_id'] != expected['profile_id']:
            raise ModuleProfileError('HAM_MOTION_PROFILE_UNSUPPORTED')
        try:
            self.processing_rules.validate(candidate)
            self.motion_rules.validate(candidate)
        except MethodPreparationError as error:
            raise ModuleProfileError('PROFILE_PARAMETERS_REJECTED', (error.code,)) from error

    def build_instrument_configuration(self, method):
        """Build a pinned candidate; never apply it to the station or dispatch."""
        request = MethodResolutionRequest(method.run_id, method.step_id, method.profile.reference,
            (), method.configuration_revision, method.layout_revision, method.operation_context)
        self.validate_profiles_against_station(request, method.profile, ())
        if method.related_profiles:
            raise ModuleProfileError('PROFILE_INSTRUMENT_SELECTION_ONLY')
        candidate = deepcopy(self.configuration)
        params = plain_value(method.profile.parameters)
        kind = method.profile.module.kind
        if kind == 'pipetting':
            params = self.effective_pipetting_parameters(method.profile)
            candidate['execution']['pipetting'].update({k: params[k] for k in
                ('aspiration_height_mm', 'dispense_height_mm')})
            candidate['execution']['liquid_class'] = params['liquid_class']
            if 'aspirate_height_mm' in candidate.get('processing', {}).get('magnet', {}):
                candidate['processing']['magnet']['aspirate_height_mm'] = params['aspiration_height_mm']
        elif kind == 'centrifuge':
            candidate['processing']['centrifuge'].update(params)
        elif kind == 'incubator':
            candidate['processing']['cytomat']['environment'] = params['environment']
        self.processing_rules.validate(candidate)
        self.motion_rules.validate(candidate)
        return candidate

    def validate_applicability(self, module, applicability):
        if applicability is None:
            return
        expected = {'magnetic_separation'} if module.kind == 'magnet' else {'transfer', 'magnetic_flowthrough_transfer'} if module.kind == 'pipetting' else set()
        if applicability.operation not in expected:
            raise ModuleProfileError('HAM_PROFILE_OPERATION_UNSUPPORTED')
        labwares = self.device_layout.execute(self.configuration['layout'])
        known = {item['model'] for item in labwares.values()}
        if (set(applicability.source_models) | set(applicability.destination_models)) - known:
            raise ModuleProfileError('HAM_PROFILE_LABWARE_MODEL_UNAVAILABLE')
        tip = labwares[self.configuration['execution']['tips']['labware']]['model']
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        available_models = {labwares[rack]['model'] for rack, _ in
            HamiltonTipInventoryInteractor().addresses(self.configuration['execution']['tips'])}
        if set(applicability.tip_models) - available_models:
            raise ModuleProfileError('HAM_PROFILE_TIP_MODEL_UNAVAILABLE')
        volume = applicability.per_aspiration_volume_uL
        channel = self.configuration['execution']['channel']
        if volume and volume.maximum > channel['max_volume_uL']:
            raise ModuleProfileError('HAM_PROFILE_VOLUME_RANGE_UNSUPPORTED')
        if applicability.operation in {'magnetic_separation', 'magnetic_flowthrough_transfer'}:
            if self.magnet_settings is None:
                raise ModuleProfileError('HAM_PROFILE_MAGNET_UNAVAILABLE')
            models = {labwares[name]['model'] for name in self.magnet_settings['labware']}
            if not applicability.source_models or not set(applicability.source_models) <= models:
                raise ModuleProfileError('HAM_PROFILE_MAGNET_LABWARE_MISMATCH')

    def validate_profile_parameters(self, draft: ModuleProfileDraft) -> ProfileValidation:
        try:
            self.validate_parameters(draft.module, draft.method_id, draft.definition_revision, draft.parameters)
            self.validate_applicability(draft.module, draft.applicability)
        except ModuleProfileError as error:
            return ProfileValidation(False, (error.code,))
        return ProfileValidation(True, ())

    def validate_profiles_against_station(self, request, profile, related):
        if not request.run_id or not request.step_id:
            raise ModuleProfileError('PROFILE_EXECUTION_CONTEXT_REQUIRED')
        if request.configuration_revision != self.configuration_revision:
            raise ModuleProfileError('PROFILE_CONFIGURATION_STALE')
        if request.layout_revision != self.layout_revision:
            raise ModuleProfileError('PROFILE_LAYOUT_STALE')
        if profile.reference != request.profile or tuple(p.reference for p in related) != request.related_profiles:
            raise ModuleProfileError('PROFILE_REFERENCE_MISMATCH')
        refs = (profile.reference, *(p.reference for p in related))
        if len(set(refs)) != len(refs):
            raise ModuleProfileError('PROFILE_SELECTION_DUPLICATE')
        for selected in (profile, *related):
            self.validate_applicability(selected.module, selected.applicability)
            if (selected.reference.device_id, selected.reference.module_id) != (selected.module.device_id, selected.module.module_id):
                raise ModuleProfileError('PROFILE_MODULE_MISMATCH')
            self.validate_parameters(selected.module, selected.method_id,
                                     selected.definition_revision, selected.parameters)
            ProfileApplicabilityInteractor().require_matching_operation(selected.applicability,
                request.operation_context, request.run_id, request.step_id)
        if related and (profile.module.kind != 'magnet' or len(related) != 1
                        or related[0].module.kind != 'pipetting'):
            raise ModuleProfileError('PROFILE_COMBINATION_UNSUPPORTED')

    def build_validated_magnetic_configuration(self, request, profile, related):
        """Prepare a separate candidate; retain the existing native magnet checks.

        One candidate uses one pipetting method. This does not implement arbitrary
        per-member HSL parameters, modify the active station, or dispatch a batch.
        """
        self.validate_profiles_against_station(request, profile, related)
        if profile.module.kind != 'magnet' or len(related) != 1:
            raise ModuleProfileError('HAM_MODULE_MAGNET_PROFILE_REQUIRED')
        parameters = self.effective_pipetting_parameters(related[0])
        candidate = deepcopy(self.configuration)
        candidate['execution']['pipetting'].update(
            aspiration_height_mm=parameters['aspiration_height_mm'],
            dispense_height_mm=parameters['dispense_height_mm'])
        candidate['execution']['liquid_class'] = parameters['liquid_class']
        if 'aspirate_height_mm' in candidate['processing']['magnet']:
            candidate['processing']['magnet']['aspirate_height_mm'] = parameters['aspiration_height_mm']
        try:
            self.magnet_rules.validate(candidate)
        except MethodPreparationError as error:
            raise ModuleProfileError('PROFILE_COMBINATION_REJECTED', (error.code,)) from error
        return candidate

    def validate_and_select_step_method(self, request: MethodResolutionRequest, profile: ModuleProfileRevision,
                related_profiles: tuple[ModuleProfileRevision, ...]) -> ResolvedModuleMethod:
        self.validate_profiles_against_station(request, profile, related_profiles)
        if related_profiles:
            raise ModuleProfileError('PROFILE_INSTRUMENT_SELECTION_ONLY')
        return ResolvedModuleMethod(request.run_id, request.step_id, profile, related_profiles,
                                    request.configuration_revision, request.layout_revision, request.operation_context)

    def translate_step_method(self, method):
        return TranslatedInstrumentMethod(method, self.build_instrument_configuration(method))

    def build_operation_configurations(self, methods):
        """Prepare isolated native snapshots per step; not batch generation or dispatch."""
        methods = tuple(methods)
        if not methods or len({m.run_id for m in methods}) != 1 or len({m.step_id for m in methods}) != len(methods):
            raise ModuleProfileError('PROFILE_OPERATION_BINDINGS_INVALID')
        if any(m.operation_context is None or m.profile.applicability is None for m in methods):
            raise ModuleProfileError('PROFILE_OPERATION_CONTEXT_REQUIRED')
        return tuple((m.step_id, self.build_instrument_configuration(m)) for m in methods)

    def validate_magnetic_transfer_methods(self, magnet, pipetting):
        """Validate peer engine selections; original step identities remain separate."""
        self.build_magnetic_transfer_configuration(magnet, pipetting)

    def build_magnetic_transfer_configuration(self, magnet, pipetting):
        if (not magnet.run_id or magnet.run_id != pipetting.run_id
                or not magnet.step_id or not pipetting.step_id or magnet.step_id == pipetting.step_id
                or magnet.configuration_revision != pipetting.configuration_revision
                or magnet.layout_revision != pipetting.layout_revision
                or magnet.profile.module.device_id != pipetting.profile.module.device_id
                or magnet.related_profiles or pipetting.related_profiles
                or magnet.profile.module.kind != 'magnet' or pipetting.profile.module.kind != 'pipetting'):
            raise ModuleProfileError('MAGNETIC_PROFILE_CONTEXT_MISMATCH')
        if magnet.profile.applicability is not None or pipetting.profile.applicability is not None:
            raise ModuleProfileError('HAM_PROFILE_USE_OPERATION_CONFIGURATIONS')
        # Translate the pair only inside the driver, retaining the old candidate validator.
        request = MethodResolutionRequest(magnet.run_id, magnet.step_id, magnet.profile.reference,
            (pipetting.profile.reference,), magnet.configuration_revision, magnet.layout_revision)
        return self.build_validated_magnetic_configuration(request, magnet.profile, (pipetting.profile,))


    def prepare_magnetic_separation(self, request, method):
        """Check a passive-rack request without preparing pipetting or dispatching."""
        self.validate_profiles_against_station(request.method, method.profile, ())
        if (method.run_id != request.method.run_id or method.step_id != request.method.step_id
                or method.profile.module.kind != 'magnet' or method.related_profiles
                or method.configuration_revision != request.method.configuration_revision
                or method.layout_revision != request.method.layout_revision):
            raise ModuleProfileError('HAM_MAGNET_PREPARED_METHOD_MISMATCH')
        if not 0 < request.duration_seconds <= 3600:
            raise ModuleProfileError('HAM_MAGNET_DURATION_UNSUPPORTED')
        targets = set(request.targets)
        bindings = request.layout.bindings
        plates = {b.labware for b in bindings if b.reference in targets}
        if len(plates) != 1 or not plates <= set(self.magnet_settings['labware']):
            raise ModuleProfileError('HAM_MAGNET_PLATE_SCOPE_UNSUPPORTED')
        plate = next(iter(plates))
        if (any(b.labware != plate for b in bindings if b.reference in targets)
                or any(b.reference not in targets for b in bindings if b.labware == plate)):
            raise ModuleProfileError('HAM_MAGNET_PLATE_SCOPE_UNSUPPORTED')
        return {'module_id': method.profile.module.module_id, 'labware': plate,
            'duration_seconds': request.duration_seconds,
            'exposure_method': 'move_plate_to_passive_magnet',
            'release_method': 'remove_plate', 'requires_batch': True,
            'execution_backend': self.magnet_settings['execution'],
            'physical_execution_supported': False, 'execution_status': 'not_started'}
