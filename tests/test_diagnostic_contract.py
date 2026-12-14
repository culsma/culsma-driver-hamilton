"""Public driver contract tests using local, scripted responses only."""
import ast
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from culsma_driver_hamilton.diagnostics.definitions import HamiltonDefinitions, HamiltonDiagnosticCode as Code
from culsma_driver_hamilton.diagnostics.native_mapping import HamiltonFaultMappingInteractor
from culsma_driver_hamilton.diagnostics.reporting import HamiltonDiagnostics
from culsma_driver_hamilton.instruments.pipetting.tips.selection import AvailableTipStock
from culsma_driver_hamilton.instruments.pipetting.execution import HamiltonAgentTransferInteractor
from culsma_driver_hamilton.venus.simulation.interactors import VenusSimulationInteractor
from culsma_driver_hamilton.venus.simulation.models import VenusHttpError
from culsma_driver_hamilton.venus.models import MethodDefinition, SubmitRequest


def test_catalog_is_shared_by_driver_and_optional_provider():
    catalog = HamiltonDefinitions.load()
    definitions = HamiltonDefinitions.document(catalog)
    assert definitions == HamiltonFaultMappingInteractor().diagnostic_definitions()
    assert set(Code) <= catalog.keys()
    assert definitions['definitions'][Code.MODEL_EMPTY]['operations'] == ['device_prepare']
    assert definitions['definitions'][Code.LOCAL_LOAD_STALE]['operations'] == ['state_update']
    for path in (Path(__file__).parents[1] / 'src/culsma_driver_hamilton/diagnostics').glob('*.py'):
        tree = ast.parse(path.read_text())
        assert not any(isinstance(n, ast.ImportFrom) and (n.module or '').startswith('culsma_os')
                       for n in ast.walk(tree))


def test_stock_missing_and_held_model_and_legacy_errors():
    tip = SimpleNamespace(model='T', index=1)
    stock = AvailableTipStock((tip,), frozenset({1}), 1)
    assert stock.check_availability('T', 10) is tip
    with pytest.raises(ValueError) as caught:
        stock.check_availability('U', 10)
    doc = caught.value.diagnostics[0]
    assert doc['facts'] == dict(requested=1, available=0, model='U')
    assert doc['recovery'] == ['update_stock', 'reprepare']
    assert str(caught.value).startswith('Required tip model U')
    rejection = HamiltonDiagnostics.load_rejection(Code.LOCAL_POSITIONS_INVALID, 'req', 'rack')
    assert rejection['diagnostics'][0]['context']['request_id'] == 'req'
    assert rejection['error'] == Code.LOCAL_POSITIONS_INVALID


def test_diagnostic_failure_cannot_replace_domain_error(monkeypatch):
    monkeypatch.setattr(HamiltonDiagnostics, 'document', Mock(side_effect=RuntimeError))
    error = HamiltonDiagnostics.preparation_error(Code.STOCK_EMPTY, 'empty', {'available': 0})
    assert error.code == Code.STOCK_EMPTY and str(error) == 'empty'
    assert not error.diagnostics and error.reporting_issues
    assert HamiltonDiagnostics.load_rejection(Code.LOCAL_LOAD_STALE, 'id', 'r')['reporting_issues']


@pytest.mark.parametrize('reply', [VenusHttpError('POST', 'analyze', 400, 'lexer string buffer overflow'),
                                   {'result': False}])
def test_analysis_rejection_and_receipt_evidence(reply):
    request = SubmitRequest('job', 'run', 'attempt', 'method', 'hash')
    method = MethodDefinition('method', 'hash', 'simulation')
    api, artifacts = Mock(), Mock()
    artifacts.prepare.return_value = 'test'
    api.exchange.side_effect = [0, reply]
    result = VenusSimulationInteractor(api, artifacts).execute(request, method)
    assert [call.args[2] for call in api.exchange.call_args_list] == ['run-state', 'analyze']
    assert result.outcome == 'rejected' and result.diagnostic == Code.ANALYSIS_REJECTED
    receipt = artifacts.save.call_args.args[1]
    assert receipt['start_requests'] == 0 and receipt['outcome'] == 'rejected'
    client = Mock()
    client.logs.return_value = {'encoding':'base64', 'offset':0,
        'content':base64.b64encode(json.dumps(receipt).encode()).decode()}
    evidence = HamiltonAgentTransferInteractor(client).read_failure_evidence(request, method)
    assert evidence['analysis']['start_requests'] == 0
    if isinstance(reply, VenusHttpError):
        assert receipt['http_error']['body'] == 'lexer string buffer overflow'
        assert evidence['analysis']['http_status'] == 400
    assert 'lexer' not in json.dumps(evidence)
    fault = HamiltonFaultMappingInteractor('simulation', 2).normalize({
        'outcome': result.outcome, 'step_id':'s',
        'payload':{'backend':{'agent_diagnostic': result.diagnostic, **evidence}}})[0]
    assert fault['execution_state'] == 'not_started' and fault['code'] == 'DEVICE_ERROR'
    assert fault['native_details']['diagnostic_facts'] == evidence['analysis']
    assert not HamiltonAgentTransferInteractor(client).read_failure_evidence(
        SubmitRequest('other','run','attempt','method','hash'), method)


def test_lost_load_reply_stays_unknown_without_replay():
    request = SubmitRequest('job', 'run', 'attempt', 'method', 'hash')
    api, artifacts = Mock(), Mock()
    api.exchange.side_effect = [0, {'result': True}, OSError('lost')]
    result = VenusSimulationInteractor(api, artifacts).execute(request, MethodDefinition('method','hash','simulation'))
    assert result.outcome == 'unknown' and result.diagnostic == Code.EXCHANGE_UNCONFIRMED
    assert [call.args[2] for call in api.exchange.call_args_list] == ['run-state', 'analyze', 'load']


def test_migrated_producers_cannot_introduce_ad_hoc_codes():
    root = Path(__file__).parents[1] / 'src/culsma_driver_hamilton'
    for path, owners in (
        ('instruments/pipetting/tips/selection.py', {'AvailableTipStock', 'TipSelector'}),
        ('simulation/interactors.py', {'HamiltonTipLoadSimulationInteractor'}),
    ):
        tree = ast.parse((root / path).read_text())
        classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name in owners]
        assert {n.name for n in classes} == owners
        for cls in classes:
            for node in ast.walk(cls):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    assert not node.value.startswith(('HAM_', 'DRV_HAM_'))
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'HamiltonDiagnosticCode':
                    assert node.attr in Code.__members__


def test_standalone_usage_is_checked_without_importing_os():
    doc = HamiltonDiagnostics.document(Code.MODEL_EMPTY, {'model':'X', 'requested':True, 'available':0},
        operation='state_update', phase='validate', execution_state='not_started')
    assert set(doc['reporting_issues']) == {'operation_mismatch', 'invalid_requested'}
    assert doc['facts'] == {}
    doc = HamiltonDiagnostics.document(Code.NO_METHOD, {}, operation='device_prepare',
        phase='prepare', execution_state='not_started')
    assert doc['reporting_issues'] == ['fields_mismatch']
