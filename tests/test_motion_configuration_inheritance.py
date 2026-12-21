"""Tip selection changes must not invalidate saved physical position facts."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.interactors.device_setup_interactor import HamiltonDeviceSetupInteractor
from culsma_driver_hamilton.instruments.plate_transport.interactors import HamiltonLabwareMotionInteractor, HamiltonMotionConfigurationInteractor
from culsma_driver_hamilton.motion_models import HamiltonCarrierRef, HamiltonLabwareMoveIntent
from culsma_driver_hamilton.models import MethodPreparationError
from culsma_driver_hamilton.repositories.motion import FileHamiltonMotionStateRepository


class MotionConfigurationFixture:
    def configuration(self):
        return {'mode': 'simulation', 'layout': {'schema': 'hamilton_layout_proposal_v1',
            'carriers': {'plates': {'model': 'CAR_HHS_3DWP', 'track': '29'}},
            'labware': {'plate': {'model': 'ABg_96_VB_DWP_2200ul', 'carrier': 'plates', 'site': '4'}}},
            'execution': {'capacities_uL': {'plate': 2200}, 'waste': 'waste',
                          'tips': {'selection_positions': ['1', '2']}},
            'processing': {'centrifuge': {'labware': ['plate'], 'loading': 'robot_transport_simulation',
                                          'module_id': 'hig', 'adapter_id': 'test-adapter'}},
            'motion': {'profile_id': 'm5_e4_hig_bucket0_r3', 'labware': 'plate', 'before_steps': {}}}

    def motion(self, config, repository):
        backend = SimpleNamespace(validate=lambda _: None, execute=lambda *args: SimpleNamespace(
            outcome='completed', consumed_tips=0, evidence={'source': 'test_backend'}))
        layout = SimpleNamespace(execute=lambda *args: None)
        emitter = SimpleNamespace(emit=lambda *args, **kwargs: ())
        return HamiltonLabwareMotionInteractor(config, HamiltonDeviceSetupInteractor.configuration_revision(config),
                                               backend, layout, repository, emitter)


def test_tip_waste_is_not_a_plate_destination(tmp_path):
    fixture = MotionConfigurationFixture()
    config = fixture.configuration()
    motion = fixture.motion(config, FileHamiltonMotionStateRepository(tmp_path / 'motion.json'))
    intent = HamiltonLabwareMoveIntent('move', HamiltonCarrierRef('plate', 'p'), 'plate',
                                      'deck:plate', config['execution']['waste'], motion.state['revision'])
    assert motion.state['location'] == intent.source
    with pytest.raises(MethodPreparationError) as error:
        motion.prepare(intent)
    assert error.value.code == 'HAM_MOTION_STALE_OR_UNSUPPORTED'
    assert motion.state['location'] == intent.source


def test_tip_candidate_change_preserves_position_and_allows_next_move(tmp_path):
    fixture = MotionConfigurationFixture()
    old = fixture.configuration()
    new = deepcopy(old)
    new['execution']['tips']['selection_positions'] = ['2']
    assert HamiltonDeviceSetupInteractor.configuration_revision(old) != HamiltonDeviceSetupInteractor.configuration_revision(new)
    path = tmp_path / 'motion.json'
    repository = FileHamiltonMotionStateRepository(path)
    saved = {'configuration_revision': HamiltonDeviceSetupInteractor.configuration_revision(old),
             'revision': 7, 'uncertain': False, 'location': 'module:hig'}
    repository.save(saved)
    before = path.read_bytes()
    motion = fixture.motion(new, repository)
    assert motion.state == saved and path.read_bytes() == before
    intent = HamiltonLabwareMoveIntent('return', HamiltonCarrierRef('plate', 'p'),
                                      'plate', 'module:hig', 'deck:plate', 7)
    result = motion.execute(motion.prepare(intent), 'attempt')
    assert result['outcome'] == 'completed'
    reopened = fixture.motion(new, FileHamiltonMotionStateRepository(path))
    assert reopened.state['location'] == 'deck:plate' and reopened.state['revision'] == 8


def test_config_change_does_not_clear_uncertainty_or_accept_stale_preparation(tmp_path):
    fixture = MotionConfigurationFixture()
    config = fixture.configuration()
    repository = FileHamiltonMotionStateRepository(tmp_path / 'motion.json')
    repository.save({'configuration_revision': 'old', 'revision': 2, 'uncertain': True, 'location': 'module:hig'})
    motion = fixture.motion(config, repository)
    with pytest.raises(MethodPreparationError, match='prior dispatch'):
        motion.require_known()
    repository.save({'configuration_revision': 'old', 'revision': 2, 'uncertain': False, 'location': 'module:hig'})
    motion = fixture.motion(config, repository)
    intent = HamiltonLabwareMoveIntent('return', HamiltonCarrierRef('plate', 'p'),
                                      'plate', 'module:hig', 'deck:plate', 2)
    prepared = motion.prepare(intent)
    motion.revision = 'new-session'
    with pytest.raises(MethodPreparationError, match='motion plan'):
        motion.describe(prepared)


def test_manual_position_restoration_changes_next_plan_without_dispatch(tmp_path):
    fixture = MotionConfigurationFixture()
    configuration = fixture.configuration()
    path = tmp_path / 'motion.json'
    motion = fixture.motion(configuration, FileHamiltonMotionStateRepository(path))
    positions = HamiltonMotionConfigurationInteractor().capabilities(configuration)['initial_locations']
    positions['plate'] = 'module:hig'
    motion.restore_labware_positions(1, positions)
    assert motion.state['location'] == 'module:hig' and motion.state['revision'] == 1
    reopened = fixture.motion(configuration, FileHamiltonMotionStateRepository(path))
    assert reopened.state == motion.state
    intent = HamiltonLabwareMoveIntent('return', HamiltonCarrierRef('plate', 'p'),
                                      'plate', 'module:hig', 'deck:plate', 1)
    prepared = motion.prepare(intent)
    motion.restore_labware_positions(2, {**positions, 'plate': 'deck:plate'})
    with pytest.raises(MethodPreparationError):
        motion.describe(prepared)
    with pytest.raises(MethodPreparationError):
        motion.restore_labware_positions(3, {**positions, 'plate': 'not-configured'})
    assert motion.state['revision'] == 2


def test_old_manual_declaration_cannot_rewind_completed_driver_motion(tmp_path):
    fixture = MotionConfigurationFixture()
    configuration = fixture.configuration()
    repository = FileHamiltonMotionStateRepository(tmp_path/'motion.json')
    motion = fixture.motion(configuration, repository)
    declared = {**HamiltonMotionConfigurationInteractor().capabilities(configuration)['initial_locations'],
                'plate':'module:hig'}
    motion.restore_labware_positions(1, declared)
    intent = HamiltonLabwareMoveIntent('return', HamiltonCarrierRef('plate','p'),
                                      'plate','module:hig','deck:plate',1)
    assert motion.execute(motion.prepare(intent),'completed-before-host-crash')['outcome'] == 'completed'
    reopened = fixture.motion(configuration, repository)
    reopened.restore_labware_positions(1, declared)  # OS receipt registration is still pending.
    assert reopened.state['revision'] == 2 and reopened.state['location'] == 'deck:plate'
    assert repository.load() == reopened.state


def test_old_manual_restore_preserves_unresolved_dispatch_for_recovery(tmp_path):
    fixture = MotionConfigurationFixture()
    configuration = fixture.configuration()
    repository = FileHamiltonMotionStateRepository(tmp_path/'motion.json')
    saved = {'configuration_revision':'old','revision':1,'location':'module:hig','uncertain':True}
    repository.save(saved)
    motion = fixture.motion(configuration, repository)
    positions = {**HamiltonMotionConfigurationInteractor().capabilities(configuration)['initial_locations'],
                 'plate':'module:hig'}
    motion.restore_labware_positions(1, positions)
    assert repository.load() == saved
    with pytest.raises(MethodPreparationError, match='prior dispatch'):
        motion.require_known()
