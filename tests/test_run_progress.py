import base64
from dataclasses import asdict
import json
from types import SimpleNamespace

import pytest
from culsma_driver_hamilton.venus.simulation.progress import VenusRunProgress
from culsma_driver_hamilton.interactors.run_progress_interactor import HamiltonRunProgressInteractor
from culsma_driver_hamilton.instruments.pipetting.execution import HamiltonAgentTransferInteractor
from culsma_driver_hamilton.remote_models import RemoteMethodRequest


def trace(detail):
    return '2026-12-02 12:00:00.001 USER : Trace - complete; ' + detail


def test_parallel_steps_and_native_action_are_observations_not_completion():
    lines = [trace('[CULSMA_BATCH] STEP_BEGIN s1'), trace('[CULSMA_BATCH] STEP_BEGIN s2'),
             trace('[CULSMA_BATCH] STEP_RETURNED s1'),
             '2026-12-02 12:00:05.001 LIBRARY: BioNex HiG : SpinAndWait - start; i_floatTimeSeconds=10']
    observed = VenusRunProgress.observe(lines)
    assert observed['current_steps'] == ['s2'] and observed['last_completed_step'] == 's1'
    assert observed['action'] == 'BioNex HiG : SpinAndWait'
    assert observed['action_state'] == 'start' and observed['completed_count'] == 1
    assert observed['reported_at'] == '2026-12-02 12:00:05.001'
    report = {'requests': [{'step_id': 's1', 'kind': 'thermal_hold'}, {'step_id': 's2', 'kind': 'centrifuge'}]}
    result = HamiltonRunProgressInteractor.describe(observed, report)
    assert result['current_steps'] == [{'step_id': 's2', 'ordinal': 2, 'kind': 'centrifuge'}]
    with pytest.raises(ValueError, match='MISMATCH'):
        HamiltonRunProgressInteractor.describe(observed, {'requests': []})


def test_release_alias_maps_to_actual_os_step():
    result = HamiltonRunProgressInteractor.describe(VenusRunProgress.observe([
        trace('[CULSMA_BATCH] STEP_BEGIN producer/condition-release')]),
        {'requests': [{'step_id': 'os-release', 'kind': 'magnetic_release', 'intent': {'producer_step_id': 'producer'}}]})
    assert result['current_steps'][0]['step_id'] == 'os-release'


@pytest.mark.parametrize('mismatch', [None, 'attempt_id', 'files', 'mode', 'schema'])
def test_publish_validates_exact_attempt_mode_and_artifact(mismatch):
    request = RemoteMethodRequest('job', 'run', 'attempt', 'method', 'digest')
    receipt = {**asdict(request), 'mode': 'simulation', 'files': {'method.hsl': 'hash'},
               'schema': 'culsma_venus_simulation_receipt_v1',
               'progress': VenusRunProgress.observe([trace('[CULSMA_BATCH] STEP_BEGIN s')])}
    if mismatch:
        receipt[mismatch] = 'wrong'
    raw = json.dumps(receipt).encode()
    client = SimpleNamespace(logs=lambda request, offset, limit: {
        'encoding': 'base64', 'offset': offset, 'next_offset': len(raw),
        'content': base64.b64encode(raw).decode()})
    backend = HamiltonAgentTransferInteractor(client)
    prepared = SimpleNamespace(mode='simulation', artifacts=[SimpleNamespace(name='method.hsl', sha256='hash')],
        report={'requests': [{'step_id': 's', 'kind': 'transfer'}]})
    events = []
    with backend.observe_progress(events.append):
        backend.publish_progress(request, prepared)
    assert len(events) == (0 if mismatch else 1)
    assert backend.progress_observer is None


def test_scoping_excludes_other_method_and_incomplete_marker():
    from culsma_driver_hamilton.venus.simulation.interactors import VenusExecutionInteractor
    text = '\n'.join(['SYSTEM : Execute method - start; Method file C:\\other.hsl',
        trace('[CULSMA_BATCH] STEP_BEGIN other'),
        'SYSTEM : Execute method - start; Method file C:\\ours.hsl',
        trace('[CULSMA_BATCH] STEP_BEGIN ours'),
        'SYSTEM : Execute method - start; Method file C:\\next.hsl',
        trace('[CULSMA_BATCH] STEP_BEGIN next')])
    lines = VenusExecutionInteractor.method_trace(None, text, 'C:\\ours.hsl')
    assert VenusRunProgress.observe(lines)['current_steps'] == ['ours']


def test_wait_loop_publishes_live_steps_without_resubmitting(monkeypatch):
    request = RemoteMethodRequest('job', 'run', 'attempt', 'method', 'digest')
    prepared = SimpleNamespace(mode='simulation', artifacts=[],
        report={'requests': [{'step_id': 's', 'kind': 'centrifuge'}]})
    states = iter(['running', 'completed'])
    def inspect(request):
        return {**asdict(request), 'mode': 'simulation', 'state': next(states)}
    receipt = {**asdict(request), 'mode': 'simulation', 'files': {},
        'schema': 'culsma_venus_simulation_receipt_v1',
        'progress': VenusRunProgress.observe([trace('[CULSMA_BATCH] STEP_BEGIN s')])}
    raw = json.dumps(receipt).encode()
    def logs(request, offset, limit):
        return {'encoding': 'base64', 'offset': 0, 'next_offset': len(raw),
                'content': base64.b64encode(raw).decode()}
    backend = HamiltonAgentTransferInteractor(SimpleNamespace(inspect=inspect, logs=logs))
    monkeypatch.setattr('culsma_driver_hamilton.interactors.agent_transfer_interactor.time.sleep', lambda _: None)
    events = []
    with backend.observe_progress(events.append):
        result = backend.wait_with_progress(request, prepared)
    assert result['state'] == 'completed' and len(events) == 2
    assert events[0]['current_steps'][0]['kind'] == 'centrifuge'


def test_move_detail_and_malformed_trace_do_not_claim_success():
    observed = VenusRunProgress.observe([trace('[CULSMA_BATCH] STEP_BEGIN move'),
                                        trace('[CULSMA_BATCH] STEP_RETURNED')])
    result = HamiltonRunProgressInteractor.describe(observed, {'requests': [
        {'step_id': 'move', 'kind': 'labware_move', 'intent': {
            'labware': 'Test A', 'source': 'E4', 'destination': 'E3'}}]})
    assert result['completed_count'] == 0
    assert result['current_steps'][0]['detail'] == 'Test A: E4 → E3'


def test_stopped_first_step_reports_no_completed_steps_for_inventory():
    blocks = VenusRunProgress.stopped_steps([trace('[CULSMA_BATCH] STEP_BEGIN a')])
    receipt = {'stopped_steps': blocks, 'stop_observed': True, 'start_requests': 1,
               'diagnostic': 'VENUS_METHOD_ABORTED', 'final_run_state': 0, 'trace_sha256': 'c'*64}
    report = {'requests': [{'step_id': step, 'kind': 'transfer'} for step in 'abc'],
              'member_step_ids': list('abc')}
    boundary = HamiltonRunProgressInteractor.proposed_restart(receipt, report)
    assert boundary['returned_step_ids'] == []
    assert boundary['interrupted_step_ids'] == ['a']
    assert HamiltonRunProgressInteractor.proposed_restart(
        {**receipt, 'stopped_steps': {'returned': [], 'interrupted': ['b']}}, report) is None


def test_stopped_block_proposes_only_closed_groups_for_review():
    lines = [trace('[CULSMA_BATCH] STEP_' + step) for step in
             ('BEGIN a', 'BEGIN b', 'RETURNED b', 'RETURNED a', 'BEGIN c')]
    blocks = VenusRunProgress.stopped_steps(lines)
    assert blocks == {'returned': ['a', 'b'], 'interrupted': ['c']}
    receipt = {'stopped_steps': blocks, 'stop_observed': True, 'start_requests': 1,
               'diagnostic': 'VENUS_METHOD_ABORTED', 'final_run_state': 0, 'trace_sha256': 'a'*64}
    report = {'requests': [{'step_id': step, 'kind': 'transfer'} for step in 'abc'],
              'member_step_ids': list('abc')}
    review = HamiltonRunProgressInteractor.proposed_restart(receipt, report)
    assert review['returned_step_ids'] == ['a', 'b'] and review['interrupted_step_ids'] == ['c']
    for change in ({'stop_observed':False}, {'start_requests':2}, {'final_run_state':1},
                   {'diagnostic':'VENUS_COMPLETION_UNCONFIRMED'},
                   {'stopped_steps':{'returned':['b'], 'interrupted':['c']}}):
        assert HamiltonRunProgressInteractor.proposed_restart({**receipt, **change}, report) is None


@pytest.mark.parametrize('steps', [
    ('BEGIN a', 'BEGIN b', 'RETURNED b'),
    ('BEGIN a', 'RETURNED a', 'BEGIN a'),
    ('BEGIN a', 'RETURNED b', 'BEGIN c'),
    ('BEGIN a', 'RETURNED a', 'BEGIN b', 'RETURNED b'),
])
def test_unresolved_or_malformed_trace_cannot_choose_a_step(steps):
    assert VenusRunProgress.stopped_steps([trace('[CULSMA_BATCH] STEP_' + s) for s in steps]) is None
