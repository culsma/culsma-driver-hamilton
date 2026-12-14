"""One borrowed VENUS SDK simulation session across statements, groups and batches."""
from threading import Lock
from typing import Protocol

from ...device_models import HamiltonOperationOutcome
from .batch import BatchProjection
from .channels import ChannelPhaseCommand
from .head96 import Head96Command
from .mounted import MountedTravelCommand
from .processing import HeaterShaker, PassiveMagnet, PlateTransport
from .station import SdkStation
from .plan import PythonSdkPlan, unsupported


class BoundSdkCommand(Protocol):
    evidence_key: str

    @property
    def required_methods(self) -> tuple[str, ...]: ...

    @property
    def planned_pickups(self) -> int: ...

    def send(self, client, receipts: list[dict]) -> int:
        """Append traceable evidence and return newly confirmed tip consumption."""
        ...


class PythonSdkBindings:
    """Only registered instrument bindings may advertise operations or emit commands."""
    shared_session = True

    def __init__(self, modules=None, *, station=None):
        self.station = station or SdkStation()
        if modules is None:
            modules = [ChannelPhaseCommand, Head96Command, MountedTravelCommand]
            if self.station.grips:
                modules.extend((PlateTransport, PassiveMagnet))
            if self.station.hhs_devices:
                modules.append(HeaterShaker)
        self.commands = {}
        self.operations = {}
        self.instrument_drivers = {}
        for module in modules:
            for operation in module.operation_kinds:
                if operation in self.operations:
                    unsupported(f'Duplicate SDK operation binding for {operation}')
                self.operations[operation] = module
            for kind in module.kinds:
                if kind in self.commands:
                    unsupported(f'Duplicate SDK command binding for {kind}')
                self.commands[kind] = module
            for instrument, operations in module.instrument_drivers.items():
                existing = self.instrument_drivers.get(instrument, ())
                self.instrument_drivers[instrument] = tuple(dict.fromkeys((*existing, *operations)))

    def bind(self, phase) -> BoundSdkCommand:
        kind = phase[0]['kind']
        if kind not in self.commands:
            unsupported(f'No Python SDK binding for {kind}')
        module = self.commands[kind]
        if hasattr(module, 'from_station'):
            return module.from_station(phase, self.station)
        return module(phase)

    def render_batch(self, operations, kinds, modules, layout, compilation, clock):
        missing = sorted(set(kinds) - self.operations.keys())
        if missing:
            unsupported(f'No complete Python SDK batch binding for {missing}')
        context = BatchProjection(self.station, modules, layout, compilation, clock)
        return context.render(operations, kinds, self.operations)


class PythonSdkBackend:
    """The host owns the open, initialized simulator and deck. Never enter, stop or restart it."""
    supports_native_magnetic = True
    processing_requires_native_batch = True

    def __init__(self, client, *, station=None):
        self.client = client
        self.batch_renderer = PythonSdkBindings(station=station)
        self._lock = Lock()
        self._uncertain = False
        self._closed = False

    def check_ready(self):
        if self._closed or self._uncertain or self.client.simulate is not True:
            unsupported('This trial requires an active, unambiguous Python SDK simulation session')

    def validate(self, prepared):
        self.check_ready()
        if prepared.mode != 'simulation' or prepared.report.get('entrypoint') != PythonSdkPlan.entrypoint:
            unsupported('Only Python SDK simulation plans can use this session')
        plan = PythonSdkPlan.read(prepared.artifacts)
        if not any(a.name == 'layout_generated.lay' and a.sha256 == plan['layout_sha256']
                   for a in prepared.artifacts):
            unsupported('SDK plan and compiled layout disagree')
        intent = prepared.intent
        if hasattr(intent, 'member_step_ids'):
            ids = list(intent.member_step_ids)
        elif hasattr(intent, 'members'):
            ids = [m.step_id for m in intent.members]
        else:
            ids = [intent.step_id]
        if plan['steps'] != ids:
            unsupported('SDK plan and requested operation identities disagree')
        commands = tuple(self.batch_renderer.bind(phase) for phase in plan['phases'])
        missing = {name for command in commands for name in command.required_methods
                   if not callable(getattr(self.client, name, None))}
        if missing:
            unsupported(f'Client does not expose {sorted(missing)}')
        if sum(c.planned_pickups for c in commands) != prepared.tip_count:
            unsupported('SDK plan and prepared pickup counts disagree')
        return commands

    def execute(self, prepared, attempt_id):
        with self._lock:
            commands = self.validate(prepared)
            count = 0
            evidence = dict(source='hamilton_venus_python_sdk', attempt_id=attempt_id,
                            simulation=True, volume_measured=False)
            checks = evidence['session_checks'] = []
            try:
                for command in commands:
                    verify = getattr(command, 'verify_session', None)
                    if verify:
                        verify(self.client, checks)
            except Exception as exc:
                evidence.update(exception_type=type(exc).__name__, detail=str(exc))
                return HamiltonOperationOutcome('rejected', evidence, 0)
            pending_stops = {}
            try:
                for index, command in enumerate(commands):
                    track = getattr(command, 'track_stops', None)
                    if track:
                        track(pending_stops)
                    actions = evidence.setdefault(command.evidence_key, {'actions': []})['actions']
                    start = len(actions)
                    try:
                        count += command.send(self.client, actions)
                    finally:
                        for receipt in actions[start:]:
                            receipt['phase_index'] = index
                outcome = 'completed'
            except Exception as exc:
                self._uncertain = True
                outcome = 'unknown'
                evidence.update(exception_type=type(exc).__name__, detail=str(exc))
                # Only compensating stops registered by this attempt. Never repeat a command.
                for stop in reversed(pending_stops.values()):
                    cleanup = evidence.setdefault('cleanup', [])
                    try:
                        stop.send(self.client, cleanup)
                    except Exception as failure:
                        cleanup[-1].update(exception_type=type(failure).__name__, detail=str(failure))
            return HamiltonOperationOutcome(outcome, evidence, count)

    def close(self):
        with self._lock:
            self._closed = True


class PythonSdkBackendFactory:
    def __init__(self, client, *, station=None):
        self.backend = PythonSdkBackend(client, station=station)

    def build(self, configuration):
        if configuration['mode'] != 'simulation' or configuration['execution_selection']['simulator'] != 'python_sdk':
            unsupported('Explicit Python SDK simulation selection required')
        self.backend.check_ready()
        return self.backend
