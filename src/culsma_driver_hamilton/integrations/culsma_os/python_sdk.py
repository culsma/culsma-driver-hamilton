"""Opt-in OS provider for an application-owned Python SDK simulator session."""
from dataclasses import replace
from .interactors.configuration_snapshot import HamiltonConfigurationSnapshotInteractor
from .providers import HamiltonOSDeviceFactory
from ...venus.python_sdk import build_sdk_bundle, build_sdk_compiler
from ...venus.python_sdk.backend import PythonSdkBackendFactory


class PythonSdkSnapshot(HamiltonConfigurationSnapshotInteractor):
    def __init__(self, bindings):
        super().__init__()
        self.bindings = bindings

    def describe(self, configuration, profile):
        snapshot = super().describe(configuration, profile)
        drivers = self.bindings.instrument_drivers
        station = self.bindings.station
        processing = configuration.get('processing', {})
        hhs = processing.get('hhs') or []
        devices = {s['module_id'] for s in (hhs if isinstance(hhs, list) else [hhs])}
        magnet = processing.get('magnet') or {}
        capabilities = {}
        for kind, choices in snapshot.processing_capabilities.items():
            if kind in drivers.get('shaker', ()):
                eligible = devices & station.hhs_devices.keys()
            elif kind in drivers.get('magnet', ()) and magnet.get('execution') == 'venus_simulation':
                eligible = {magnet['module_id']}
            else:
                continue
            available = {}
            for module, settings in choices.items():
                if module not in eligible:
                    continue
                if kind == 'magnetic_separation' or settings.get('loading') == 'robot_transport_simulation':
                    plates = [p for p in settings['labware'] if p in station.grips]
                    if not plates:
                        continue
                    settings = {**settings, 'labware': plates}
                available[module] = settings
            if available:
                capabilities[kind] = available
        return replace(snapshot, instrument_drivers=dict(drivers),
            processing_capabilities=capabilities, motion_capabilities={},
            transfer_selection_capabilities=('pipette_mix',))


class HamiltonPythonSdkTrialFactory(HamiltonOSDeviceFactory):
    def __init__(self, client, *, station=None):
        super().__init__(PythonSdkBackendFactory(client, station=station), build_sdk_bundle)

    def execution_implementations(self):
        from culsma_os.driver_framework.execution_mode import SimulationExecutionImplementation
        return (SimulationExecutionImplementation('python_sdk', 'Hamilton Python SDK trial', self.build_selected),)

    def build_compiler(self):
        from .compilation import HamiltonCompilationAdapter, HamiltonCompilationInteractor
        return HamiltonCompilationInteractor(HamiltonCompilationAdapter(build_sdk_compiler()))

    def build_configuration_snapshot_reader(self):
        return PythonSdkSnapshot(self.backend_factory.backend.batch_renderer)

    def execution_snapshot(self, port, backend):
        return self.build_configuration_snapshot_reader()
