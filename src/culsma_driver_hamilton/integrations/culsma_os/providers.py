"""Optional composition boundary: core driver business code imports no OS implementation."""
import json
import os
from pathlib import Path
from culsma_driver_hamilton.instruments.pipetting.planning import HamiltonTransferTranslator
from culsma_driver_hamilton.assembly import build_program_bundle_preparer, build_configuration_profile
from culsma_driver_hamilton.interactors.device_setup_interactor import HamiltonDeviceSetupInteractor
from culsma_driver_hamilton.repositories.device_setup import FileHamiltonDeviceSetupRepository
from culsma_driver_hamilton.interactors.device_execution_interactor import HamiltonDeviceExecutionInteractor
from culsma_driver_hamilton.instruments.pipetting.execution import HamiltonAgentTransferInteractor
from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
from culsma_driver_hamilton.instruments.plate_transport.interactors import HamiltonMotionConfigurationInteractor
from culsma_driver_hamilton.repositories.motion import FileHamiltonMotionStateRepository


class HamiltonVenusTransferInteractor(HamiltonAgentTransferInteractor):
    """Use the same method receipts and operation identities in the OS process."""

    station_schema = 'culsma_hamilton_venus_station_v1'
    unavailable_message = 'VENUS station is unavailable, busy or isolated'

    def matching_binding(self, station):
        return station.get('generated_methods_available')

    def close(self):
        self.client.runtime.wait_for_execution()


class HamiltonVenusBackendFactory:
    def settings(self, configuration):
        legacy_path = os.environ.get('CULSMA_HAMILTON_VENUS_LEGACY_CONFIG')
        legacy = {}
        if legacy_path:
            url = configuration.get('agent', {}).get('url')
            if 'venus' in configuration or url == 'http://127.0.0.1:8767':
                legacy = json.loads(Path(legacy_path).read_text(encoding='utf-8'))

        settings = {
            'schema': 'culsma_hamilton_venus_v1',
            'methods': [method for method in legacy.get('methods', [])
                        if method.get('backend') != 'local_model'],
            'allow_physical_execution': legacy.get('allow_physical_execution', False),
            'allow_venus_simulation': legacy.get('allow_venus_simulation', True),
        }
        route = configuration.get('venus', legacy.get('venus'))
        if route is not None:
            settings['venus'] = route
        return settings

    def build(self, configuration, workspace):
        from culsma_driver_hamilton.venus.station import VenusStationClient, station_for_workspace
        from culsma_driver_hamilton.venus.initialization.contract import InitializationContract
        settings = self.settings(configuration)
        settings['methods'] = [InitializationContract.migrate_registration(method, workspace)
                               for method in settings['methods']]
        if ('venus' in settings and 'layout' in configuration
                and not any(method.get('operation') == 'initialize' for method in settings['methods'])):
            exported = build_configuration_profile().exporter.execute(configuration['layout'])
            layout = next(artifact.content for artifact in exported.artifacts
                          if artifact.name == 'layout_generated.lay')
            settings['methods'].append(InitializationContract.prepare(
                layout, Path(workspace).resolve(), settings['venus']))
        station = station_for_workspace(Path(workspace).resolve(), settings)
        legacy = configuration.get('agent', {})
        return HamiltonVenusTransferInteractor(
            VenusStationClient(station, configuration['mode']),
            wait_timeout=legacy.get('wait_timeout', 1800),
            poll_interval=legacy.get('poll_interval', 0.1),
            simulation_backend=(configuration.get('execution_selection') or {}).get('simulator') or 'venus',
            generated_methods=station.generated_methods,
        )


class HamiltonLocalSimulationBackendFactory:
    """Explicit local composition; never selected by Agent connection failure."""
    def __init__(self, loadout_path, workspace, independent_runs=False, magnetic_loadout_path=None):
        self.loadout_path, self.workspace = loadout_path, workspace
        self.independent_runs = independent_runs
        self.magnetic_loadout_path = magnetic_loadout_path

    def build(self, configuration, *, context=None):
        from culsma_driver_hamilton.simulation.interactors import HamiltonLocalSimulationInteractor
        from culsma_driver_hamilton.simulation.repository import FileHamiltonSimulationRepository
        from culsma_driver_hamilton.simulation.interactors import HamiltonLocalSimulationProfileInteractor
        workspace = self.workspace
        if context is not None:
            from culsma_os.workspace_manager.state.storage import StationPathInteractor
            selection = configuration['execution_selection']
            workspace = StationPathInteractor().simulation_workspace(
                context, selection['simulator'], configuration['device_id'], workspace)
        loadout, workspace = HamiltonLocalSimulationProfileInteractor().select(
            configuration, self.loadout_path, workspace, self.magnetic_loadout_path)
        if self.independent_runs:
            from culsma_driver_hamilton.simulation.run_interactor import HamiltonRunSimulationInteractor
            return HamiltonRunSimulationInteractor(workspace, loadout)
        return HamiltonLocalSimulationInteractor(FileHamiltonSimulationRepository(workspace), loadout)


class HamiltonOSDeviceFactory:
    def build_compiler(self):
        from culsma_driver_hamilton.assembly import build_transfer_compiler
        from .compilation import HamiltonCompilationAdapter, HamiltonCompilationInteractor
        return HamiltonCompilationInteractor(HamiltonCompilationAdapter(build_transfer_compiler()))

    def execution_implementations(self):
        from culsma_os.driver_framework.execution_mode import (
            SimulationExecutionImplementation, PhysicalExecutionImplementation)
        if isinstance(self.backend_factory, HamiltonLocalSimulationBackendFactory):
            return (SimulationExecutionImplementation('local_model', 'Hamilton local model', self.build_selected),)
        return (SimulationExecutionImplementation('venus', 'Hamilton VENUS simulator', self.build_selected),
                SimulationExecutionImplementation('local_model', 'Hamilton local model', self.build_selected),
                PhysicalExecutionImplementation('Hamilton hardware', self.build_selected))

    def legacy_execution_selection(self, configuration):
        mode = configuration['mode']
        simulator = ('local_model' if isinstance(self.backend_factory, HamiltonLocalSimulationBackendFactory)
                     else configuration.get('agent', {}).get('simulation_backend', 'venus'))
        return {'mode': mode, 'simulator': simulator if mode == 'simulation' else None}

    def configuration_for_execution(self, configuration, selection):
        from copy import deepcopy
        value = deepcopy(configuration)
        value['mode'] = selection.mode.value
        value['execution_selection'] = selection.as_record()
        return value

    def selected_configuration(self, context, selection):
        value = FileHamiltonDeviceSetupRepository().read(context.config_path)
        value = self.configuration_for_execution(value, selection)
        return HamiltonDeviceSetupInteractor(None, build_configuration_profile()).validate(value)

    @staticmethod
    def build_instrument_methods(configuration, configuration_revision, layout_revision):
        from .interactors.module_methods import HamiltonModuleMethodInteractor
        return HamiltonModuleMethodInteractor(configuration, configuration_revision, layout_revision, build_configuration_profile())

    def __init__(self, backend_factory=None, preparer_factory=None):
        self.backend_factory = backend_factory or HamiltonVenusBackendFactory()
        self.preparer_factory = preparer_factory

    def build_venus(self, context, configuration):
        from culsma_os.workspace_manager.state.storage import StationPathInteractor
        workspace = os.environ.get('CULSMA_HAMILTON_VENUS_WORKSPACE')
        if workspace is None:
            workspace = StationPathInteractor().device_state_directory(context) / 'venus'
        return self.backend_factory.build(configuration, workspace)

    def build_backend(self, context, configuration):
        if isinstance(self.backend_factory, HamiltonLocalSimulationBackendFactory):
            return self.backend_factory.build(configuration, context=context)
        if not isinstance(self.backend_factory, HamiltonVenusBackendFactory):
            return self.backend_factory.build(configuration)
        selection = configuration.get('execution_selection') or {}
        if selection.get('simulator') == 'python_sdk':
            from ...venus.python_sdk.plan import unsupported
            unsupported('Select the Python SDK trial provider with a bound simulator session')
        if selection.get('simulator') == 'local_model':
            return HamiltonLocalSimulationBackendFactory(
                Path(os.environ['CULSMA_HAMILTON_LOCAL_LOADOUT']),
                Path(os.environ['CULSMA_HAMILTON_LOCAL_WORKSPACE']),
                magnetic_loadout_path=os.environ.get('CULSMA_HAMILTON_LOCAL_MAGNETIC_LOADOUT'),
            ).build(configuration, context=context)
        return self.build_venus(context, configuration)

    def configuration_profile(self):
        from culsma_driver_hamilton.interactors.labware_interactor import HamiltonDeviceConfigurationProfileInteractor
        return HamiltonDeviceConfigurationProfileInteractor(build_configuration_profile())

    def build_physical_permission(self, context):
        if not isinstance(self.backend_factory, HamiltonVenusBackendFactory):
            return None
        from culsma_os.driver_framework.execution_mode import ExecutionSelectionInteractor
        selection = ExecutionSelectionInteractor().selection(self, context)
        configuration = self.selected_configuration(context, selection)
        from culsma_driver_hamilton.models import MethodPreparationError
        backend = self.build_venus(context, configuration)

        def physical_permission(enabled=None):
            try:
                return backend.physical_permission(enabled)
            except MethodPreparationError as error:
                raise ValueError(error.code) from error

        return physical_permission

    def build_station_service(self, context):
        if not isinstance(self.backend_factory, HamiltonVenusBackendFactory):
            return None
        from culsma_os.driver_framework.execution_mode import ExecutionSelectionInteractor
        selection = ExecutionSelectionInteractor().selection(self, context)
        configuration = self.selected_configuration(context, selection)
        from culsma_driver_hamilton.interactors.initialization_interactor import HamiltonInitializationInteractor
        from culsma_driver_hamilton.interactors.native_maintenance_interactor import HamiltonNativeMaintenanceInteractor
        backend = self.build_venus(context, configuration)
        initialization = HamiltonInitializationInteractor(backend.client) if configuration['mode'] == 'physical' else None
        return HamiltonNativeMaintenanceInteractor(backend, initialization)

    def build_fault_tests(self, context):
        if not isinstance(self.backend_factory, HamiltonLocalSimulationBackendFactory):
            return None
        from culsma_driver_hamilton.simulation.fault_test_interactor import HamiltonFaultTestInteractor
        return HamiltonFaultTestInteractor(self.backend_factory.loadout_path)

    def build_consumable_replacement(self, context):
        from culsma_driver_hamilton.interactors.consumable_replacement_interactor import HamiltonConsumableReplacementInteractor
        from culsma_os.driver_framework.execution_mode import ExecutionSelectionInteractor
        selection = ExecutionSelectionInteractor().selection(self, context)
        configuration = self.selected_configuration(context, selection)
        if getattr(self.backend_factory, 'independent_runs', False):
            return None
        return HamiltonConsumableReplacementInteractor(configuration, self.build_backend(context, configuration))

    def build_labware_editor(self):
        from culsma_driver_hamilton.interactors.labware_interactor import HamiltonLabwareInteractor
        return HamiltonLabwareInteractor(FileHamiltonDeviceSetupRepository(), build_configuration_profile())

    def build_instrument_settings(self):
        from culsma_driver_hamilton.interactors.instrument_settings_interactor import HamiltonInstrumentSettingsInteractor
        setup = HamiltonDeviceSetupInteractor(FileHamiltonDeviceSetupRepository(), build_configuration_profile())
        return HamiltonInstrumentSettingsInteractor(setup)

    def build_workspace_reader(self):
        from culsma_driver_hamilton.interactors.workspace_interactor import HamiltonWorkspaceReadInteractor
        profile = build_configuration_profile()
        return HamiltonWorkspaceReadInteractor(
            HamiltonDeviceSetupInteractor(FileHamiltonDeviceSetupRepository(), profile), profile)

    def build_configuration_snapshot_reader(self):
        from .interactors.configuration_snapshot import HamiltonConfigurationSnapshotInteractor
        independent = getattr(self.backend_factory, 'independent_runs', False)
        return HamiltonConfigurationSnapshotInteractor('run' if independent else 'station',
            local_vortex=independent and isinstance(self.backend_factory, HamiltonLocalSimulationBackendFactory))

    def build_layout_reader(self):
        from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonConfiguredLayoutInteractor
        return HamiltonConfiguredLayoutInteractor(FileHamiltonDeviceSetupRepository(), build_configuration_profile())

    def build(self, context):
        from culsma_os.driver_framework.execution_mode import ExecutionSelectionInteractor
        return ExecutionSelectionInteractor().build(self, context)

    def build_selected(self, context, selection):
        # Optional integration imports only: normal Hamilton preparation does not require the OS.
        from culsma_os.workspace_manager.models import WorkspaceAddress
        from culsma_os.driver_framework.interactors import NormalizedReceiptInteractor
        layout_profile = build_configuration_profile()
        configuration = self.selected_configuration(context, selection)
        backend = self.build_backend(context, configuration)
        from culsma_os.workspace_manager.state.storage import StationPathInteractor
        motion_state = FileHamiltonMotionStateRepository(StationPathInteractor().device_state_directory(context)/('hamilton-motion.json' if configuration['mode'] == 'physical' else 'hamilton-motion-simulation.json'))
        from .interactors.profile_execution import HamiltonProfiledDeviceExecutionInteractor
        preparer = (self.preparer_factory() if self.preparer_factory else
                    build_program_bundle_preparer(configuration.get('pipetting_backend', 'venus_sdk')))
        port = HamiltonProfiledDeviceExecutionInteractor(preparer,configuration,backend,motion_state,layout_profile=layout_profile)
        positions = {key:WorkspaceAddress(**value) for key,value in configuration['bindings'].items()}
        catalogue = port.describe_workspace()
        from culsma_driver_hamilton.simulation.interactors import HamiltonLocalSimulationInteractor
        if isinstance(backend, HamiltonLocalSimulationInteractor) and port.simulation_scope == 'station':
            backend.set_station_aspiration_methods(catalogue.get('aspiration_methods', ()))
        capacities = {(p['labware'],p['well']):p['capacity_uL'] for p in catalogue['locations']}
        capacities.update({(address.labware,address.well):configuration['execution']['capacities_uL'][address.labware]
                           for address in positions.values()})
        geometries = port.carrier_geometries()
        snapshot = self.execution_snapshot(port, backend).describe(configuration, layout_profile)
        from culsma_driver_hamilton.interactors.fault_interactor import HamiltonFaultMappingInteractor
        return port,snapshot,positions,capacities,NormalizedReceiptInteractor(HamiltonFaultMappingInteractor(configuration['mode']), fault_schema=2)


    def execution_snapshot(self, port, backend):
        from .interactors.configuration_snapshot import HamiltonConfigurationSnapshotInteractor
        return HamiltonConfigurationSnapshotInteractor(port.simulation_scope,
            local_vortex=getattr(backend, 'supports_local_hhs_vortex', False))


class HamiltonLanguageProgramExecutorFactory:
    def build(self):
        from culsma_os.bootstrap import LanguageProgramExecutorFactory
        return LanguageProgramExecutorFactory().build()


class HamiltonLocalOSDeviceFactory(HamiltonOSDeviceFactory):
    """Explicit offline OS profile; no Agent and no automatic remote fallback."""
    def __init__(self):
        from pathlib import Path
        loadout = Path(os.environ['CULSMA_HAMILTON_LOCAL_LOADOUT'])
        workspace = Path(os.environ['CULSMA_HAMILTON_LOCAL_WORKSPACE'])
        if not loadout.is_file() or loadout.is_symlink():
            raise ValueError('HAMILTON_LOCAL_LOADOUT_REQUIRED')
        super().__init__(HamiltonLocalSimulationBackendFactory(loadout, workspace, independent_runs=True,
            magnetic_loadout_path=os.environ.get('CULSMA_HAMILTON_LOCAL_MAGNETIC_LOADOUT')))

    def build(self, context):
        return super().build(context)
