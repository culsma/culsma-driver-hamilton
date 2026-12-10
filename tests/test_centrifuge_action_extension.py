"""Exercise a second instrument through real batch emission and the local model.

Extensions below are test-only examples, not production centrifugation policies.
They neither connect to VENUS nor establish physical performance.
"""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import re
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.action_receipts import ActionReceiptModules
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
from culsma_driver_hamilton.instruments.centrifuge.batch import CentrifugeBatchAction
from culsma_driver_hamilton.interactors.simulation_clock_interactor import HamiltonSimulationClockInteractor
from culsma_driver_hamilton.native_actions import NativeActionContext
from culsma_driver_hamilton.operations import ResolvedContainerRef
from culsma_driver_hamilton.processing_models import HamiltonCentrifugeIntent
from test_processing_load_sequence import station


class ExampleCentrifugeRampAction(CentrifugeBatchAction):
    """An explicitly selected test ramp, confined to this instrument's action."""

    def __init__(self, acceleration, deceleration):
        self.acceleration = acceleration
        self.deceleration = deceleration

    def render(self, intent, context):
        settings = {**context.settings, 'acceleration_percent': self.acceleration,
                    'deceleration_percent': self.deceleration}
        return super().render(intent, replace(context, settings=settings))

    def report(self, context):
        return {**super().report(context), 'example_centrifuge_ramp': {
            'acceleration_percent': self.acceleration,
            'deceleration_percent': self.deceleration,
            'planned_cycles': len(context.settings['cycles']),
            'execution': 'not_submitted'}}


class ExampleCentrifugeRampReceipt:
    """Report observed model events, never promote a plan to a measurement."""

    def receipt_values(self, prepared, outcome, evidence):
        plan = prepared.report.get('example_centrifuge_ramp')
        if plan is None:
            return {}
        observed = [deepcopy(event['parameters'])
                    for event in evidence.get('action_results', ())
                    if event.get('kind') == 'spin_wait' and event.get('status') == 'returned']
        matched = len(observed) == plan['planned_cycles'] and all(
            Decimal(event['acceleration']) == plan['acceleration_percent'] and
            Decimal(event['deceleration']) == plan['deceleration_percent']
            for event in observed)
        return {'example_centrifuge_ramp_result': {
            'source': evidence.get('source'), 'outcome': outcome,
            'observed_cycles': observed,
            'all_cycles_observed': outcome == 'completed' and matched}}


def centrifuge_operations(bindings):
    return tuple(SimpleNamespace(
        intent=HamiltonCentrifugeIntent(step, (ResolvedContainerRef(plate),), gs, 'g', seconds),
        bindings=bindings, description={})
        for step, plate, gs, seconds in (
            ('spin_b', 'batch_B', 250, 2), ('spin_a', 'batch_A', 700, 3)))


def test_example_operations_keep_distinct_targets_force_and_duration():
    operations = centrifuge_operations([])
    assert [(op.intent.step_id, op.intent.targets[0].container_id,
             op.intent.drive_value, op.intent.duration_seconds) for op in operations] == [
                 ('spin_b', 'batch_B', 250, 2), ('spin_a', 'batch_A', 700, 3)]


@pytest.mark.parametrize('acceleration,deceleration', [(40, 75), (65, 20)])
def test_instrument_extension_methods_do_not_mutate_shared_context(tmp_path, acceleration, deceleration):
    device, _, bindings = station(tmp_path, 'centrifuge')
    intent = centrifuge_operations(bindings)[0].intent
    settings = {**device.centrifuge.settings,
                'cycles': {intent.step_id: {'buckets': {'0': 'batch_B'}}}}
    original = deepcopy(settings)
    context = NativeActionContext(device, settings, HamiltonExecutionContext('simulation'),
                                  HamiltonSimulationClockInteractor(device.configuration))
    action = ExampleCentrifugeRampAction(acceleration, deceleration)
    lines = action.render(intent, context)
    assert f'SpinAndWait(250,{acceleration},{deceleration},2)' in '\n'.join(lines)
    assert action.report(context)['example_centrifuge_ramp'] == {
        'acceleration_percent': acceleration, 'deceleration_percent': deceleration,
        'planned_cycles': 1, 'execution': 'not_submitted'}
    assert settings == original


@pytest.mark.parametrize('acceleration,deceleration', [(40, 75), (65, 20)])
def test_centrifuge_extension_crosses_prepare_emit_execute_and_receipt(tmp_path, acceleration, deceleration):
    device, backend, bindings = station(tmp_path, 'centrifuge')
    operations = centrifuge_operations(bindings)
    baseline = device.prepare_batch('baseline', operations)
    original_settings = deepcopy(device.centrifuge.settings)
    device.execution_batches.native_actions.modules['centrifuge'] = ExampleCentrifugeRampAction(
        acceleration, deceleration)
    device.action_receipts = ActionReceiptModules((
        *device.action_receipts.modules, ExampleCentrifugeRampReceipt()))
    before = backend.snapshot()
    prepared = device.prepare_batch('extended', operations)
    assert backend.snapshot() == before  # Preparation must not execute a device.
    assert device.centrifuge.settings == original_settings
    assert prepared.report['requests'] == baseline.report['requests']
    assert prepared.report['action_reports'] == baseline.report['action_reports']
    assert prepared.tip_count == baseline.tip_count == 0
    hsl = next(a.content.decode('latin1') for a in prepared.artifacts
               if a.name == prepared.report['entrypoint'])
    expected = next(a.content.decode('latin1') for a in baseline.artifacts
                    if a.name == baseline.report['entrypoint'])
    for gs, seconds in [(250, 2), (700, 3)]:
        assert hsl.count(f'SpinAndWait({gs},{acceleration},{deceleration},{seconds})') == 1
        expected = expected.replace(f'SpinAndWait({gs},100,100,{seconds})',
                                    f'SpinAndWait({gs},{acceleration},{deceleration},{seconds})')
    # Native checksum changes with the body; all executable lines must otherwise
    # remain identical, including loading, stop checks and cleanup.
    assert re.sub(r'\$\$checksum=[0-9a-f]{8}', '$$checksum=ignored', hsl) == re.sub(
        r'\$\$checksum=[0-9a-f]{8}', '$$checksum=ignored', expected)
    result = device.execute(prepared, 'centrifuge-extension')
    assert result['outcome'] == 'completed', result
    payload = result['payload']
    assert payload['preparation_report'] == prepared.report
    assert payload['preparation_report']['example_centrifuge_ramp']['execution'] == 'not_submitted'
    receipt = payload['example_centrifuge_ramp_result']
    assert receipt['all_cycles_observed'] is True
    assert receipt['source'] == 'local_model'
    assert [(Decimal(e['gs']), Decimal(e['seconds'])) for e in receipt['observed_cycles']] == [
        (250, 2), (700, 3)]
    assert payload['backend']['physical_execution'] is False
    assert payload['backend']['vendor_simulation'] is False
    assert 'reporting_errors' not in payload
    state = backend.snapshot()['state']
    assert state['spin_count'] == 2
    assert Decimal(state['virtual_time_seconds']) == 5
    for name in ('batch_A', 'batch_B'):
        assert state['plate_locations'][name] == f'deck:{name}'
        assert state['vessels'][name] == before['state']['vessels'][name]
    assert state['available_tips'] == before['state']['available_tips']


@pytest.mark.parametrize('outcome,events,matched', [
    ('completed', [], False),
    ('unknown', [('returned', 40, 75)], False),
    ('rejected', [('returned', 40, 75)], False),
    ('completed', [('failed', 40, 75)], False),
    ('completed', [('returned', 100, 100)], False),
    ('completed', [('returned', 40, 75)], True),
])
def test_extension_receipt_requires_returned_matching_events(outcome, events, matched):
    prepared = SimpleNamespace(report={'example_centrifuge_ramp': {
        'planned_cycles': 1, 'acceleration_percent': 40, 'deceleration_percent': 75}})
    evidence = {'source': 'local_model', 'action_results': [
        {'kind': 'spin_wait', 'status': status,
         'parameters': {'acceleration': str(accel), 'deceleration': str(decel)}}
        for status, accel, decel in events]}
    original = deepcopy(evidence)
    receipt = ExampleCentrifugeRampReceipt().receipt_values(prepared, outcome, evidence)
    assert receipt['example_centrifuge_ramp_result']['all_cycles_observed'] is matched
    assert evidence == original
    assert ExampleCentrifugeRampReceipt().receipt_values(SimpleNamespace(report={}), outcome, evidence) == {}
