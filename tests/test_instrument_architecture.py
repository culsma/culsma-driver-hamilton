"""Instrument ownership and compatibility are independent of CLI/OS composition."""
import ast
from copy import deepcopy
import importlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from culsma_driver_hamilton.instruments.pipetting.configuration import planning_context
from culsma_driver_hamilton.instruments.pipetting.tips.models import TipMethod
from culsma_driver_hamilton.instruments.pipetting.tips.state import HamiltonTipState
from culsma_driver_hamilton.models import MethodPreparationError

ROOT = Path(__file__).resolve().parents[1]
IMPORTS = json.loads((ROOT / 'tests/fixtures/instrument_imports.json').read_text())
EXPORTS = json.loads((ROOT / 'tests/fixtures/instrument_exports.json').read_text())


@pytest.mark.parametrize('old,new', IMPORTS.items())
def test_legacy_imports_export_the_same_objects(old, new):
    legacy = importlib.import_module(old)
    importlib.import_module(new)
    # Compare against the pre-migration public definitions. An intersection of
    # current namespaces would silently pass if an export disappeared on one side.
    for name, target in EXPORTS[old].items():
        module, symbol = target.split(':')
        assert getattr(legacy, name) is getattr(importlib.import_module(module), symbol), (old, name)


def test_production_uses_owners_and_tip_decisions_do_not_import_host_or_preparation():
    source = ROOT / 'src'
    for path in source.rglob('*.py'):
        module = '.'.join(path.relative_to(source).with_suffix('').parts)
        if module.endswith('.__init__'):
            module = module[:-9]
        if module in IMPORTS:
            continue  # The only allowed consumers are compatibility export files.
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, (ast.ImportFrom, ast.Import)):
                continue
            targets = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or '']
            if isinstance(node, ast.ImportFrom) and node.level:
                package = module.split('.') if path.name == '__init__.py' else module.split('.')[:-1]
                targets = ['.'.join(package[:len(package)-node.level+1] + ([targets[0]] if targets[0] else []))]
            for target in targets:
                assert target not in IMPORTS, (path, target)
                if 'instruments' in path.parts:
                    assert not target.startswith(('culsma_os', 'culsma_driver_hamilton.integrations.culsma_os')), (path, target)
                if path.parts[-2:] == ('tips', 'selection.py'):
                    assert not any(word in target for word in ('interactors', 'planning', 'configuration'))


def test_device_components_import_without_os_or_hamilton_python_client():
    code = '''
import importlib, importlib.abc, sys
class NoHost(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('culsma_os', 'hamilton_venus') or fullname.startswith('culsma_driver_hamilton.integrations.'):
            raise AssertionError('Instrument imported its consumer: ' + fullname)
sys.meta_path.insert(0, NoHost())
from culsma_driver_hamilton.assembly import build_transfer_compiler, build_program_bundle_preparer
build_transfer_compiler()
build_program_bundle_preparer()
from culsma_driver_hamilton.instruments.centrifuge.interactors import HamiltonCentrifugeInteractor
from culsma_driver_hamilton.instruments.incubator.interactors import HamiltonIncubationInteractor
from culsma_driver_hamilton.instruments.magnet.interactors import HamiltonMagneticInteractor
'''
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_simulator_selection_keeps_native_and_local_without_trial_fallback():
    from culsma_driver_hamilton.interactors.device_setup_interactor import HamiltonDeviceSetupInteractor
    from test_tip_selection import mixed_inputs

    _, layout, execution, _ = mixed_inputs()
    setup = HamiltonDeviceSetupInteractor(None)
    config = dict(schema='culsma_hamilton_device_v1', device_id='test', mode='simulation',
                  layout=layout, execution=execution, bindings={}, well_positions={})
    for simulator in ('venus', 'local_model'):
        selected = dict(mode='simulation', simulator=simulator)
        assert setup.validate(dict(config, execution_selection=selected))['execution_selection'] == selected
    with pytest.raises(MethodPreparationError) as error:
        setup.validate(dict(config, execution_selection=dict(mode='simulation', simulator='python_sdk')))
    assert error.value.code == 'HAM_EXECUTION_SELECTION_INVALID'


def configured_execution():
    return {'environment_id': 'any-station', 'channel': {'id': 'channel', 'min_volume_uL': 1,
        'max_volume_uL': 300, 'volume_resolution_uL': .1}, 'liquid_class': 'water',
        'tips': {'labware': 'rack-X', 'available_positions': ['1', 'rack-Y/7']},
        'tip_methods': {'small': {'min_volume_uL': 1, 'max_volume_uL': 50, 'liquid_class': 'small-water'},
                        'large': {'min_volume_uL': 10, 'max_volume_uL': 300, 'liquid_class': 'large-water'}}}


def test_shared_configuration_preserves_ranges_and_legacy_stock_contract():
    execution = configured_execution()
    original = deepcopy(execution)
    placements = {'rack-X': {'model': 'small'}, 'rack-Y': {'model': 'large'}}
    catalogue = {'small': SimpleNamespace(tip_capacity_uL=50), 'large': SimpleNamespace(tip_capacity_uL=300)}
    context = planning_context(execution, placements, catalogue, ())
    assert context.max_volume_uL == 300
    assert [t.resource_id for t in context.tip_capabilities] == ['rack-X', 'rack-Y']
    assert execution == original
    method = TipMethod('small', 50, 1, 50, 'water')
    assert method.supports(1) and method.supports(50) and not method.supports(50.1)
    assert context.tip_capabilities[1].supports(150)
    del execution['tip_methods']
    with pytest.raises(MethodPreparationError, match='Mixed models'):
        planning_context(execution, placements, catalogue, ())
    execution['tips']['available_positions'] = ['1']
    legacy = planning_context(execution, placements, catalogue, ())
    assert legacy.max_volume_uL == 50 and legacy.tip_capabilities == ()


def test_tip_state_restores_identity_receipts_and_rejects_bad_restore_atomically():
    configuration = {'device_id': 'any-device', 'execution': configured_execution()}
    state = HamiltonTipState(configuration)
    state.restore_supply_loads({'rack-Y': {'positions': ['7'], 'request_id': 'new-load'}})
    fingerprint = state.tip_stock_fingerprint()
    prepared = SimpleNamespace(tip_count=1, report={'tip_resource_requirements': {'rack-Y': 1},
        'tip_selections': [{'step_id': 'mix', 'action_id': 'mix:stroke:0', 'rack': 'rack-Y',
                            'position': '7', 'pickup': True}]})
    assert state.tip_requirements(prepared) == {'rack-Y': 1}
    assert state.record_tip_consumption(prepared, 'unknown', 1, {}) == {}
    assert state.tip_stock_fingerprint() == fingerprint
    evidence = {'pipetting': {'actions': [{'step_id': 'mix', 'stroke_id': 'mix:stroke:0',
        'action': 'tip_pickup', 'main_error': 0}]}}
    assert state.record_tip_consumption(prepared, 'unknown', 1, evidence) == {'rack-Y': 1}
    assert state.remaining_tip_positions() == ['rack-X/1']
    before = deepcopy(vars(state))
    with pytest.raises(MethodPreparationError):
        state.restore_consumables({'rack-Y': 2})
    assert vars(state) == before
    state.restore_consumables({'rack-X': 1})
    assert state.remaining_tip_positions() == ['rack-Y/7']
    state.reset()
    assert state.next_tip_index == 0 and state.tip_load_ids == {}
    assert state.remaining_tip_positions() == ['rack-X/1', 'rack-Y/7']


@pytest.mark.parametrize('value', [0, -1, True, None, '300', float('inf'), float('nan')])
@pytest.mark.parametrize('configured', [False, True])
def test_invalid_channel_limit_retains_structured_error_in_context_and_compiler(value, configured):
    from processing_fixture import ProgramBundleFixture
    from culsma_driver_hamilton.assembly import build_program_bundle_preparer
    from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor

    program, layout, execution, bindings = ProgramBundleFixture.inputs()
    execution['channel']['max_volume_uL'] = value
    if configured:
        model = layout['labware']['tips']['model']
        execution['tip_methods'] = {model: {'min_volume_uL': 10, 'max_volume_uL': 1000,
                                           'liquid_class': execution['liquid_class']}}
    with pytest.raises(MethodPreparationError) as direct:
        planning_context(execution, layout['labware'], HamiltonDeviceLayoutInteractor.models, ())
    assert direct.value.code == 'HAM_BUNDLE_CAPACITY_INVALID'
    with pytest.raises(MethodPreparationError) as compiled:
        build_program_bundle_preparer().compile(program, layout, execution, bindings)
    assert compiled.value.code == direct.value.code
