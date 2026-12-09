"""Bounded HSL monitoring bodies preserve per-channel evidence and failure paths."""
from types import SimpleNamespace
from culsma_driver_hamilton.instruments.pipetting.monitoring import HamiltonPipettingMonitoringEmitter


def test_monitoring_helper_checks_missing_duplicate_and_channel_error_results():
    source = '\n'.join(HamiltonPipettingMonitoringEmitter().headers())
    assert source.count('function CheckChannel(') == 1
    assert 'if(results.GetSize()<3)' in source
    assert 'if(matches!=1)' in source
    assert 'GetPositionFromNum(channel,value)' in source
    assert '"[CULSMA_PIPETTING] RESULT ",token," error=",resultError' in source
    assert 'return(resultError);' in source


def test_after_uses_channel_identity_and_preserves_immediate_or_deferred_failure():
    emitter = HamiltonPipettingMonitoringEmitter()
    action = SimpleNamespace(stroke=SimpleNamespace(action_id='stroke'), native_action='aspirate')
    profile = SimpleNamespace(monitoring=SimpleNamespace(enabled=True), channel_index=6)
    immediate = emitter.after(action, profile, cleanup=True)
    deferred = emitter.after(action, profile, cleanup=True, defer_failure=True)
    assert len(immediate) == len(deferred) == 3
    assert f'CheckChannel(ML_STAR,stepResults,"{emitter.token(action)}",6)' in immediate[0]
    assert 'if(monitoringError<0) { Cleanup(); abort; }' in deferred
    assert 'if(monitoringError!=0) { monitoringPhaseError=1; }' in deferred
    assert 'pipetting_monitoring_failed' in immediate[-1]
    assert 'Cleanup(); abort;' in immediate[-1]
    profile.monitoring.enabled = False
    assert emitter.after(action, profile) == []
