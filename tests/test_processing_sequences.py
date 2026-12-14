"""Instrument plans determine order before either vendor adapter translates it."""
from pathlib import Path
import ast

import pytest

from culsma_driver_hamilton.instruments.heater_shaker.sequence import (
    HeaterShakerLoad, HeaterShakerPhase as Phase, HeaterShakerSequence,
)
from culsma_driver_hamilton.instruments.magnet.sequence import MagnetMove, MagnetWait, MagnetSequence


@pytest.mark.parametrize('temperature,speed,expected', [
    (None, 500, [Phase.START_SHAKER, Phase.START_HOLD, Phase.WAIT_HOLD, Phase.STOP_SHAKER]),
    (37, None, [Phase.START_HEAT, Phase.WAIT_TEMPERATURE, Phase.START_HOLD, Phase.WAIT_HOLD, Phase.STOP_HEAT]),
    (37, 500, [Phase.START_HEAT, Phase.WAIT_TEMPERATURE, Phase.START_SHAKER, Phase.START_HOLD,
               Phase.WAIT_HOLD, Phase.STOP_SHAKER, Phase.STOP_HEAT]),
])
def test_heater_shaker_sequence(temperature, speed, expected):
    load = HeaterShakerLoad(temperature, speed)
    actions = HeaterShakerSequence.plan((load,), (10,))
    assert [a.phase for a in actions] == [
        Phase.LOAD, Phase.STOP_SHAKER_BEFORE, Phase.STOP_HEAT_BEFORE, Phase.LOCK,
        *expected, Phase.UNLOCK, Phase.UNLOAD]


def test_exchange_routes_belong_to_the_instrument_plan():
    load = HeaterShakerLoad(37, None, 'step', 'heater', 'home', 'heater_site')
    actions = HeaterShakerSequence.plan((load,), (5,))
    assert [a.route for a in actions if a.route] == [('home', 'heater_site'), ('heater_site', 'home')]
    fixed = HeaterShakerLoad(37, None, 'step', 'heater', 'home')
    assert all(a.route is None for a in HeaterShakerSequence.plan((fixed,), (5,)))


def test_parallel_segments_share_barriers_and_never_restart_shaking():
    loads = tuple(HeaterShakerLoad(37, 500, step) for step in ('one', 'two'))
    actions = HeaterShakerSequence.plan(loads, ('3600', '1'))
    phases = [a.phase for a in actions]
    assert phases.count(Phase.START_SHAKER) == 2
    assert phases.count(Phase.WAIT_TEMPERATURE) == 2
    assert max(i for i, p in enumerate(phases) if p == Phase.WAIT_TEMPERATURE) < phases.index(Phase.START_SHAKER)
    assert max(i for i, p in enumerate(phases) if p == Phase.STOP_HEAT) < phases.index(Phase.UNLOCK)
    for interval in ('3600', '1'):
        assert [(a.phase, a.load.step_id) for a in actions if a.seconds == interval] == [
            (Phase.START_HOLD, 'one'), (Phase.START_HOLD, 'two'),
            (Phase.WAIT_HOLD, 'one'), (Phase.WAIT_HOLD, 'two')]


@pytest.mark.parametrize('loads,intervals', [((), (1,)), ((HeaterShakerLoad(37, None),), ())])
def test_no_partial_heater_shaker_sequence(loads, intervals):
    with pytest.raises(ValueError):
        HeaterShakerSequence.plan(loads, intervals)


def test_magnet_sequence_preserves_separate_release():
    args = dict(labware='plate', module_id='rack')
    docking = [dict(kind='magnetic_dock', **args), dict(kind='magnetic_wait', seconds=3, **args)]
    release = [dict(kind='magnetic_remove', **args)]
    assert MagnetSequence.plan(docking, 'dock') == (
        MagnetMove('plate', 'plate', 'dock'), MagnetWait('plate', 'rack', 3))
    assert MagnetSequence.plan(release, 'dock') == (MagnetMove('plate', 'dock', 'plate'),)


@pytest.mark.parametrize('instrument,owner', [('heater_shaker', 'HeaterShakerSequence'), ('magnet', 'MagnetSequence')])
def test_instrument_sequence_contract(instrument, owner):
    # The names, common entry and dependency direction are part of the driver architecture.
    root = Path(__file__).parents[1] / 'src/culsma_driver_hamilton'
    tree = ast.parse((root / 'instruments' / instrument / 'sequence.py').read_text())
    sequence = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == owner)
    assert any(isinstance(node, ast.FunctionDef) and node.name == 'plan' for node in sequence.body)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            paths = [node.module or ''] if isinstance(node, ast.ImportFrom) else [n.name for n in node.names]
            for path in paths:
                assert not {'venus', 'python_sdk', 'hamilton_venus', 'culsma_os', 'integrations'} & set(path.split('.'))
