"""An instrument change crosses common preparation and execution through contracts."""
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
import pytest

from culsma_driver_hamilton.action_results import HamiltonModuleReport, ModuleReportCollection
from culsma_driver_hamilton.action_receipts import ActionReceiptModules
from culsma_driver_hamilton.models import MethodArtifact
from culsma_driver_hamilton.processing_models import (
    HamiltonThermalHoldIntent, HamiltonMagneticIntent, PreparedHamiltonMagnetic,
    PreparedHamiltonHeaterShaker, PreparedHamiltonIncubation, HamiltonCentrifugeIntent,
)
from culsma_driver_hamilton.operations import ResolvedContainerRef
from culsma_driver_hamilton.instruments.incubator.interactors import HamiltonIncubationInteractor
from culsma_driver_hamilton.instruments.incubator.receipts import IncubationActionReceipt
from culsma_driver_hamilton.instruments.heater_shaker.receipts import HeaterShakerActionReceipt
from culsma_driver_hamilton.instruments.magnet.receipts import MagneticActionReceipt
from culsma_driver_hamilton.instruments.pipetting.receipts import PipettingActionReceipt
from culsma_driver_hamilton.native_actions import NativeActionModules, NativeActionContext
from culsma_driver_hamilton.execution_context import HamiltonExecutionContext
from culsma_driver_hamilton.interactors.simulation_clock_interactor import HamiltonSimulationClockInteractor
from test_processing_load_sequence import station
from culsma_driver_hamilton.device_models import HamiltonOperationOutcome
from culsma_driver_hamilton.interactors.execution_batch_interactor import HamiltonBatchPreparationInteractor


class ReceiptBackend(HamiltonBatchPreparationInteractor):
    """Explicit backend double: tests receipt transport, not vendor execution."""
    def execute(self, prepared, attempt_id):
        return HamiltonOperationOutcome('completed', {'receipt_test_double': True})


class ExampleIncubationReceipt:
    def receipt_values(self, prepared, outcome, evidence):
        # An extension can inspect backend evidence, without modifying an executor.
        return {'example_incubation': {'method_outcome': outcome,
                                      'backend_keys': sorted(evidence)}}


@pytest.mark.parametrize('batch', [False, True])
def test_incubation_extension_reports_and_receipts_reach_both_entry_points(tmp_path, monkeypatch, batch):
    device, _, bindings = station(tmp_path, 'cytomat')
    if not batch:
        device.backend = device.incubation.backend = ReceiptBackend()
    original = HamiltonIncubationInteractor.prepare

    def prepare_with_report(self, *args, **kwargs):
        prepared = original(self, *args, **kwargs)
        return replace(prepared, report={**prepared.report, 'example_module_field': {'value': 17}})

    monkeypatch.setattr(HamiltonIncubationInteractor, 'prepare', prepare_with_report)
    device.action_receipts = ActionReceiptModules((*device.action_receipts.modules, ExampleIncubationReceipt()))
    intent = HamiltonThermalHoldIntent('hold', (ResolvedContainerRef('batch_A'),), 37, 2)
    if batch:
        prepared = device.prepare_batch('batch', (SimpleNamespace(intent=intent, bindings=bindings, description={}),))
        report = prepared.report['action_reports']['hold']
    else:
        prepared = device.incubation.prepare(intent, bindings)
        report = prepared.report
    assert report['example_module_field'] == {'value': 17}
    result = device.execute(prepared, 'trial')
    assert result['outcome'] == 'completed'
    payload = result['payload']
    assert payload['example_incubation'] == {
        'method_outcome': 'completed', 'backend_keys': sorted(payload['backend'])}
    propagated = payload['preparation_report']['action_reports']['hold'] if batch else payload['processing']
    assert propagated['example_module_field'] == {'value': 17}
    # Preparation is never promoted to measured per-step execution evidence by a batch.
    assert propagated['execution'] == ('not_submitted' if batch else 'completed')
    assert payload['preparation_report'] == prepared.report
    assert prepared.report_values() == prepared.report
    copied = prepared.report_values()
    copied.clear()
    assert prepared.report
    assert prepared.report_artifacts() == prepared.artifacts


@pytest.mark.parametrize('outcome', ['completed', 'unknown', 'rejected'])
@pytest.mark.parametrize('producer', [None, 'hold'])
def test_magnet_phase_evidence_stays_in_module(outcome, producer):
    intent = HamiltonMagneticIntent('magnet', (ResolvedContainerRef('plate'),), 2, producer)
    prepared = PreparedHamiltonMagnetic(intent, (), {'module_id': 'm', 'request': {'duration': 2}}, 'r')
    receipt = MagneticActionReceipt().receipt_values(prepared, outcome, {})
    assert receipt['phases'] == (({'verify_removed': 'returned'} if producer else
                                 {'dock': 'returned', 'wait': 'returned'}) if outcome == 'completed' else {})
    receipt['request']['duration'] = 999
    assert prepared.report['request']['duration'] == 2


@pytest.mark.parametrize('model,handler', [(PreparedHamiltonIncubation, IncubationActionReceipt),
                                          (PreparedHamiltonHeaterShaker, HeaterShakerActionReceipt)])
@pytest.mark.parametrize('outcome', ['completed', 'unknown', 'rejected'])
def test_processing_receipt_preserves_outcome_and_report(model, handler, outcome):
    intent = HamiltonThermalHoldIntent('hold', (ResolvedContainerRef('plate'),), 37, 2)
    prepared = model(intent, (), {'custom': {'v': 17}, 'execution': 'not_submitted'}, 'r', 'simulation')
    receipt = handler().receipt_values(prepared, outcome, {})
    assert receipt['processing']['execution'] == outcome
    receipt['processing']['custom']['v'] = 99
    assert prepared.report['custom']['v'] == 17
    assert handler().receipt_values(SimpleNamespace(), outcome, {}) == {}
    assert MagneticActionReceipt().receipt_values(prepared, outcome, {}) == {}


def test_common_collections_are_instrument_independent():
    raw = b'{"value":17}'
    artifact = MethodArtifact('custom.json', 'application/json', raw, sha256(raw).hexdigest())
    collection = ModuleReportCollection()
    report = HamiltonModuleReport('custom', artifact)
    collection.reports = (report,)
    assert report.value() == {'value': 17}
    assert collection.report_values() == {'custom': {'value': 17}}
    assert collection.report_artifacts() == (artifact,)
    collection.reports = (report, report)
    with pytest.raises(ValueError, match='Duplicate module report'):
        collection.report_values()
    assert ActionReceiptModules(()).receipt_values(None, 'unknown', {}) == {}
    assert 'liquid_verification' in PipettingActionReceipt().receipt_values(None, 'unknown', {})
    duplicate = ActionReceiptModules((ExampleIncubationReceipt(), ExampleIncubationReceipt())).receipt_values(None, 'unknown', {})
    assert duplicate['example_incubation']['method_outcome'] == 'unknown'
    assert duplicate['reporting_errors'][0]['code'] == 'receipt_field_conflict'


@pytest.mark.parametrize('kind,command', [('cytomat', 'StorePlateByPosition'),
                                        ('hhs', 'StartTempCtrl'), ('centrifuge', 'SpinAndWait')])
def test_processing_action_commands_and_reports_are_owned_by_instrument(tmp_path, kind, command):
    device, _, _ = station(tmp_path, kind)
    owner = {'cytomat': device.incubation, 'hhs': device.heater_shaker, 'centrifuge': device.centrifuge}[kind]
    intent = (HamiltonCentrifugeIntent('step', (ResolvedContainerRef('batch_A'),), 250, 'g', 2)
              if kind == 'centrifuge' else HamiltonThermalHoldIntent('step', (ResolvedContainerRef('batch_A'),), 37, 2))
    settings = {**owner.settings, 'step_labware': {'step': 'batch_A'},
                'cycles': {'step': {'buckets': {'0': 'batch_A'}}}}
    if kind == 'cytomat':
        settings['step_environments'] = {'step': owner.environment(intent)}
    if kind == 'hhs':
        settings['step_settings'] = {'step': owner.settings}
    context = NativeActionContext(device, settings, HamiltonExecutionContext('simulation'),
                                  HamiltonSimulationClockInteractor(device.configuration))
    modules = NativeActionModules.standard()
    action = modules.modules[kind]
    lines = action.render(intent, context)
    assert command in '\n'.join(lines)
    assert modules.render(kind, intent, context) == lines
    assert modules.reports({kind: context}) == action.report(context)


@pytest.mark.parametrize('route', ['motion', 'batch'])
def test_special_execution_routes_also_cross_common_receipt_boundary(route):
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from culsma_driver_hamilton.motion_models import PreparedHamiltonLabwareMove
    from culsma_driver_hamilton.execution_batch_models import PreparedHamiltonExecutionBatch

    model = PreparedHamiltonLabwareMove if route == 'motion' else PreparedHamiltonExecutionBatch
    prepared = object.__new__(model)
    object.__setattr__(prepared, 'report', {'module_extension': 17})
    device = object.__new__(HamiltonDeviceExecutionInteractor)
    device.action_receipts = ActionReceiptModules((ExampleIncubationReceipt(),))

    def execute(prepared, attempt_id):
        return {'outcome': 'unknown', 'payload': {'backend': {'unconfirmed': True}}}

    if route == 'motion':
        device.motion = SimpleNamespace(execute=execute)
    else:
        device.execution_batches = SimpleNamespace(execute=execute)
    result = device.execute(prepared, 'trial')
    assert result['payload']['preparation_report'] == {'module_extension': 17}
    assert result['payload']['example_incubation']['method_outcome'] == 'unknown'


class BrokenReceipt:
    def receipt_values(self, prepared, outcome, evidence):
        evidence['native_error'] = 999
        prepared.report['extension'] = 'mutated'
        raise RuntimeError('formatter failed after hardware returned')


class ReservedReceipt:
    def receipt_values(self, prepared, outcome, evidence):
        return {'backend': {'native_error': 999}, 'preparation_report': {}}


class UnserializableReceipt:
    def receipt_values(self, prepared, outcome, evidence):
        return {'bad_value': object()}


@pytest.mark.parametrize('bad,code', [(BrokenReceipt(), 'receipt_format_failed'),
                                    (ReservedReceipt(), 'receipt_field_conflict'),
                                    (UnserializableReceipt(), 'receipt_format_failed')])
@pytest.mark.parametrize('outcome', ['completed', 'unknown', 'rejected'])
def test_receipt_failures_never_erase_execution_resources_or_evidence(bad, code, outcome):
    from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
    from copy import deepcopy
    prepared = PreparedHamiltonIncubation(None, (), {'extension': 'original'}, 'r', 'simulation')
    device = object.__new__(HamiltonDeviceExecutionInteractor)
    device.action_receipts = ActionReceiptModules((bad, ExampleIncubationReceipt()))
    raw = {'outcome': outcome, 'consumed_resources': {'tips': 1},
           'payload': {'backend': {'native_error': 0}, 'consumable_positions': ['tips/1']}}
    calls = []

    def execute_operation(prepared, attempt_id):
        calls.append(attempt_id)
        return deepcopy(raw)

    device.execute_operation = execute_operation
    result = device.execute(prepared, 'trial')
    assert calls == ['trial']
    assert result['outcome'] == outcome
    assert result['consumed_resources'] == raw['consumed_resources']
    assert result['payload']['backend'] == raw['payload']['backend']
    assert result['payload']['consumable_positions'] == ['tips/1']
    assert result['payload']['preparation_report'] == prepared.report == {'extension': 'original'}
    assert result['payload']['reporting_errors'][0]['code'] == code
    assert result['payload']['example_incubation']['backend_keys'] == ['native_error']


def test_preparation_report_failure_does_not_hide_backend_return():
    class BadPrepared:
        def report_values(self):
            raise ValueError('bad report')
    result = {'outcome': 'completed', 'consumed_resources': {}, 'payload': {'backend': {'native_error': 0}}}
    assert ActionReceiptModules(()).enrich(BadPrepared(), result) is result
    assert result['outcome'] == 'completed' and result['payload']['backend'] == {'native_error': 0}
    assert result['payload']['reporting_errors'] == [
        {'code': 'preparation_report_failed', 'error_type': 'ValueError'}]


def test_receipt_module_cannot_overwrite_route_owned_extension_fields():
    class RouteConflict:
        def receipt_values(self, *args):
            return {'route_extension': 'overwritten'}
    result = {'outcome': 'unknown', 'payload': {'backend': {}, 'route_extension': 'original'}}
    prepared = PreparedHamiltonIncubation(None, (), {}, 'r', 'simulation')
    ActionReceiptModules((RouteConflict(),)).enrich(prepared, result)
    assert result['payload']['route_extension'] == 'original'
    assert result['payload']['reporting_errors'][0]['fields'] == ['route_extension']
