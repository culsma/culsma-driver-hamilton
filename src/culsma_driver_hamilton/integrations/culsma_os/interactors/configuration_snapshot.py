"""Read the same configuration capabilities used by execution, without a backend."""
from culsma_os.device_manager.models import DeviceConfigurationSnapshot, ExecutionFeedbackCapabilities
from culsma_driver_hamilton.assembly import build_configuration_profile
from culsma_driver_hamilton.interactors.device_setup_interactor import HamiltonDeviceSetupInteractor
from culsma_driver_hamilton.repositories.device_setup import FileHamiltonDeviceSetupRepository
from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
from culsma_driver_hamilton.instruments.plate_transport.interactors import HamiltonMotionConfigurationInteractor
from culsma_driver_hamilton.instruments.pipetting.planning import HamiltonTransferTranslator
from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonConfigurationSnapshotInteractor:
    def __init__(self, simulation_scope='station', *, local_vortex=False):
        self.simulation_scope = simulation_scope
        self.local_vortex = local_vortex

    def execute(self, path):
        profile = build_configuration_profile()
        configuration = HamiltonDeviceSetupInteractor(FileHamiltonDeviceSetupRepository(), profile).execute(path)
        return self.describe(configuration, profile)

    def validate_stock_transition(self, path, previous_path, consumption):
        """Count-only legacy history refers to the original ordered installed pool."""
        if previous_path is None:
            return
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        repository = FileHamiltonDeviceSetupRepository()
        before, after = repository.read(previous_path), repository.read(path)
        if before['device_id'] != after['device_id'] or before['mode'] != after['mode']:
            return
        inventory = HamiltonTipInventoryInteractor()
        old, new = inventory.resources(before['execution']), inventory.resources(after['execution'])
        for rack in old.keys() & new.keys():
            if consumption.get(rack, 0) and old[rack] != new[rack]:
                raise MethodPreparationError('HAM_TIP_HISTORY_POOL_CHANGED',
                    f'{rack}: preserve the installed ordered pool; use selection_positions to restrict candidates')

    def transfer_assessor(self, path, revision):
        from culsma_driver_hamilton.instruments.pipetting.aspiration.preflight import HamiltonAspirationPreflightInteractor
        profile = build_configuration_profile()
        configuration = HamiltonDeviceSetupInteractor(FileHamiltonDeviceSetupRepository(), profile).execute(path)
        if HamiltonDeviceSetupInteractor.configuration_revision(configuration) != revision:
            raise ValueError('SETUP_DEVICE_SNAPSHOT_UNAVAILABLE')
        return HamiltonAspirationPreflightInteractor(configuration, profile)

    def describe(self, configuration, profile):
        tips = configuration['execution']['tips']
        tip_resource = tips['labware'] or configuration['device_id'] + ':unconfigured-tips'
        mode = configuration['mode']
        processing = HamiltonProcessingConfigurationInteractor()
        capabilities = processing.capabilities(configuration)
        drivers = {'pipetting': ('transfer',), **processing.instrument_drivers(mode, local_vortex=self.local_vortex)}
        drivers['plate_transport'] = ('labware_move',)
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        stock = HamiltonTipInventoryInteractor().initial_stock(configuration)
        resources = {(rack or tip_resource): len(positions) for rack, positions in stock.items()}
        details = {}
        if hasattr(DeviceConfigurationSnapshot, 'transfer_limitations'):
            from culsma_os.device_manager.models import LimitationStatus, TransferLimitation
            details['transfer_limitations'] = tuple(
                TransferLimitation(row.requirement, LimitationStatus(row.status), row.limitation)
                for row in HamiltonTransferTranslator.constraint_methods.values() if not row.fulfilled)
        return DeviceConfigurationSnapshot(
            configuration['device_id'], mode,
            HamiltonDeviceSetupInteractor.configuration_revision(configuration),
            (configuration['device_id'] + ':pipettor',), 'unverified',
            resources,
            HamiltonDeviceLayoutInteractor(profile).geometries(configuration['layout']), 1,
            capabilities,
            ExecutionFeedbackCapabilities(('operation', 'batch')),
            transfer_requirements=HamiltonTransferTranslator.supported_requirements(), **details,
            supports_transfer=True, setup_required=True, simulation_scope=self.simulation_scope,
            motion_capabilities=HamiltonMotionConfigurationInteractor().capabilities(configuration),
            instrument_drivers=drivers,
            consumable_positions=HamiltonTipInventoryInteractor().position_choices(configuration),
            transfer_selection_capabilities=(('pipette_mix',) +
                (('centrifuge_supernatant',) if capabilities.get('centrifuge') else ()))
)
