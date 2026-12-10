"""Constrain native routes and dispatch once; the OS registers station positions."""
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
import json
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.motion_models import HamiltonCarrierRef, HamiltonLabwareMoveIntent, PreparedHamiltonLabwareMove
from culsma_driver_hamilton.instruments.plate_transport.method import HamiltonTransportMethodInteractor


class HamiltonMotionConfigurationInteractor:
    profile_id = 'm5_e4_hig_bucket0_r3'

    def validate(self, configuration):
        value = configuration.get('motion')
        if value is None:
            return None
        if (not isinstance(value, dict) or set(value) != {'profile_id', 'labware', 'before_steps'}
                or value['profile_id'] != self.profile_id
                or type(value['labware']) is not str):
            raise MethodPreparationError('HAM_MOTION_PROFILE_UNSUPPORTED', 'Named native route required')
        name = value['labware']
        layout = configuration['layout']
        if layout.get('schema') != 'hamilton_layout_proposal_v1':
            raise MethodPreparationError('HAM_MOTION_GEOMETRY_UNSUPPORTED',
                'This named HiG route requires its commissioned proposal layout; imported layouts need route validation')
        item = layout['labware'].get(name, {})
        if (item.get('model') != 'ABg_96_VB_DWP_2200ul' or item.get('site') != '4'
                or layout['carriers'].get(item.get('carrier')) != {'model': 'CAR_HHS_3DWP', 'track': '29'}
                or name == 'culsma_hig_bucket0'):
            raise MethodPreparationError('HAM_MOTION_GEOMETRY_UNSUPPORTED', 'E4 requires the declared plate on carrier track 29 site 4')
        centrifuge = configuration.get('processing', {}).get('centrifuge', {})
        from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
        compatible = HamiltonProcessingLabwareInteractor().resolve(configuration, centrifuge, 'HAM_MOTION_HIG_BINDING_REQUIRED')
        if name not in compatible['labware'] or centrifuge.get('loading') != 'robot_transport_simulation':
            raise MethodPreparationError('HAM_MOTION_HIG_BINDING_REQUIRED', 'The HiG processing route must use transported loading')
        routes = value['before_steps']
        allowed = {self.home(name), 'module:'+centrifuge['module_id']}
        if (not isinstance(routes, dict) or any(type(k) is not str or not k or not isinstance(v, list) or not v
                or any(not isinstance(r, dict) or set(r) != {'labware', 'destination'}
                       or r['labware'] != name or r['destination'] not in allowed for r in v)
                for k, v in routes.items())):
            raise MethodPreparationError('HAM_MOTION_ROUTE_UNSUPPORTED', 'Only E4 and HiG bucket0 endpoints are available')
        return deepcopy(value)

    def home(self, labware): return 'deck:'+labware

    def capabilities(self, configuration):
        settings = self.validate(configuration)
        if settings is None: return {}
        plate = settings['labware']
        dock = 'module:'+configuration['processing']['centrifuge']['module_id']
        return {'initial_locations': {n: self.home(n) for n in configuration['layout']['labware']},
            'destinations': [self.home(plate), dock], 'movable_labware': [plate],
            'docks': {dock: {'labware': [plate], 'module_id': configuration['processing']['centrifuge']['module_id']}},
            'before_steps': settings['before_steps']}


class HamiltonLabwareMotionInteractor:
    def __init__(self, configuration, revision, backend, layout, repository, emitter=None):
        self.settings = HamiltonMotionConfigurationInteractor().validate(configuration)
        self.configuration, self.revision, self.backend = deepcopy(configuration), revision, backend
        self.layout, self.repository = layout, repository
        self.emitter = emitter or HamiltonTransportMethodInteractor()
        self.preparations = {}
        self.state = repository.load()
        if self.settings is None:
            if self.state is not None:
                raise MethodPreparationError('HAM_MOTION_SAVED_STATE_MISMATCH', 'A motion-enabled station cannot drop its position guard')
            return
        if self.state is None:
            self.state = {'configuration_revision': revision, 'revision': 0, 'uncertain': False,
                'location': HamiltonMotionConfigurationInteractor().home(self.settings['labware'])}
        # The saved configuration field is provenance, not a validity condition for position facts.
        destinations = HamiltonMotionConfigurationInteractor().capabilities(configuration)['destinations']
        if (not isinstance(self.state, dict) or set(self.state) != {'configuration_revision','revision','uncertain','location'}
                or type(self.state['revision']) is not int
                or self.state['revision'] < 0 or type(self.state['uncertain']) is not bool
                or self.state['location'] not in destinations):
            raise MethodPreparationError('HAM_MOTION_SAVED_STATE_MISMATCH', 'Persisted dispatch state has invalid fields or an unsupported location')

    def restore_labware_positions(self, revision, positions):
        """Adopt host-declared placement without generating or executing a method."""
        if self.settings is None:
            raise MethodPreparationError('HAM_MOTION_UNSUPPORTED', 'No configured plate transport')
        caps = HamiltonMotionConfigurationInteractor().capabilities(self.configuration)
        location = positions.get(self.settings['labware'])
        if (type(revision) is not int or revision < 0 or location not in caps['destinations']
                or set(positions) != set(caps['initial_locations'])
                or any(positions[k] != value for k, value in caps['initial_locations'].items()
                       if k != self.settings['labware'])):
            raise MethodPreparationError('HAM_MOTION_POSITION_INVALID', 'Invalid declared labware placement')
        # Driver completion can be durable before its OS receipt is registered.
        # Replaying an older declaration must not rewind that evidence or clear uncertainty.
        if revision < self.state['revision']:
            return
        if revision == self.state['revision']:
            if self.state['location'] != location:
                raise MethodPreparationError('HAM_MOTION_POSITION_CONFLICT', 'Different placements at the same state revision')
            return
        self.require_known()
        updated = {**self.state, 'revision': revision, 'location': location}
        self.repository.save(updated)
        self.state = updated
        self.preparations.clear()

    def require_known(self):
        if self.settings is None:
            raise MethodPreparationError('HAM_MOTION_NOT_CONFIGURED', 'No Hamilton motion route configured')
        if self.state['uncertain']:
            raise MethodPreparationError('HAM_MOTION_UNCERTAIN', 'A prior dispatch requires explicit reconciliation')

    def require_location(self, labware, module=False):
        if self.settings is None or labware != self.settings['labware']: return
        self.require_known()
        expected = ('module:'+self.configuration['processing']['centrifuge']['module_id'] if module
                    else HamiltonMotionConfigurationInteractor().home(labware))
        if self.state['location'] != expected:
            raise MethodPreparationError('HAM_MOTION_LOCATION_REQUIRED', 'The plate must be at the required endpoint')

    def begin_batch(self, initial):
        self.require_known()
        if initial != self.state:
            raise MethodPreparationError('HAM_BATCH_PLAN_STALE', 'Placement changed before submission')
        self.state = {**deepcopy(initial), 'uncertain': True}
        self.repository.save(self.state)

    def finish_batch(self, initial, final, outcome):
        if outcome == 'unknown':
            return
        self.state = deepcopy(final if outcome == 'completed' else initial)
        self.repository.save(self.state)

    def convert(self, intent):
        carrier = intent.carrier
        return HamiltonLabwareMoveIntent(intent.step_id,
            HamiltonCarrierRef(carrier.namespace, carrier.carrier_id, carrier.instance_id),
            intent.labware, intent.source, intent.destination, intent.position_revision)

    def validate(self, intent):
        self.require_known()
        capabilities = HamiltonMotionConfigurationInteractor().capabilities(self.configuration)
        if (intent.labware != self.settings['labware'] or intent.source == intent.destination
                or intent.source not in capabilities['destinations'] or intent.destination not in capabilities['destinations']
                or intent.position_revision != self.state['revision'] or intent.source != self.state['location']):
            raise MethodPreparationError('HAM_MOTION_STALE_OR_UNSUPPORTED', 'Route or position revision changed')

    def prepare(self, intent):
        converted = self.convert(intent)
        self.validate(converted)
        layout = self.layout.execute(self.configuration['layout'], self.configuration['execution']['waste'])
        artifacts = self.emitter.emit(converted, layout, mode=self.configuration['mode'], adapter_id=self.configuration['processing']['centrifuge']['adapter_id'])
        request = {k: v for k, v in asdict(converted).items() if k != 'carrier'}
        report = {'entrypoint': 'labware_move_generated.hsl', 'operation_kind': 'labware_move',
            'request': request, 'carrier': asdict(converted.carrier), 'profile_id': self.settings['profile_id'],
            'physical_transport': self.configuration['mode'] == 'physical', 'position_measured': False, 'planned_tip_consumption': 0,
            'simulation_fidelity': 'vendor_native_get_put_with_firmware_motion_skipped' if self.configuration['mode'] == 'simulation' else 'vendor_execution',
            'physical_execution_supported': True}
        prepared = PreparedHamiltonLabwareMove(converted, artifacts, report, self.revision, self.configuration['mode'])
        self.backend.validate(prepared)
        self.preparations[id(prepared)] = (prepared, self.fingerprint(prepared))
        return prepared

    def fingerprint(self, prepared):
        return sha256(json.dumps({'intent': asdict(prepared.intent), 'report': prepared.report,
            'revision': prepared.configuration_revision, 'mode': prepared.mode,
            'artifacts': [(a.name, a.sha256, sha256(a.content).hexdigest()) for a in prepared.artifacts]},
            sort_keys=True, allow_nan=False).encode()).hexdigest()

    def describe(self, prepared):
        entry = self.preparations.get(id(prepared))
        if (entry is None or entry[0] is not prepared or entry[1] != self.fingerprint(prepared)
                or prepared.configuration_revision != self.revision or prepared.mode != self.configuration['mode']):
            raise MethodPreparationError('HAM_MOTION_PREPARATION_INVALID', 'Foreign, changed or consumed motion plan')
        self.validate(prepared.intent)
        return {**deepcopy(prepared.report), 'step_id': prepared.intent.step_id, 'resource_requirements': {},
            'artifact_hashes': {a.name: a.sha256 for a in prepared.artifacts}, 'execution_status': 'prepared'}

    def execute(self, prepared, attempt_id):
        self.describe(prepared)
        del self.preparations[id(prepared)]
        previous = deepcopy(self.state)
        self.state['uncertain'] = True
        self.repository.save(self.state)  # Must be durable before the first possible vendor dispatch.
        try:
            result = self.backend.execute(prepared, attempt_id)
            outcome = result.outcome if result.outcome in ('completed','rejected','unknown') else 'unknown'
            if type(result.consumed_tips) is not int or result.consumed_tips != 0:
                outcome = 'unknown'
            evidence = deepcopy(result.evidence)
        except Exception as error:
            outcome, evidence = 'unknown', {'exception_type': type(error).__name__}
        if outcome == 'completed':
            after = {**previous, 'revision': previous['revision']+1, 'location': prepared.intent.destination}
            self.repository.save(after)
            self.state = after
        elif outcome == 'rejected':
            self.repository.save(previous)
            self.state = previous
        payload = {**deepcopy(prepared.report), 'backend': evidence, 'attempt_id': attempt_id,
                   'phases': {'move': 'returned' if outcome == 'completed' else outcome}}
        return {'outcome': outcome, 'mode': self.configuration['mode'], 'step_id': prepared.intent.step_id,
            'configuration_revision': self.revision, 'consumed_resources': {}, 'payload': payload}
