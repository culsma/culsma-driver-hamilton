"""Read the same configuration capabilities used by execution, without a backend."""
from culsma_os.device_manager.models import DeviceConfigurationSnapshot, ExecutionFeedbackCapabilities
from culsma_driver_hamilton.assembly import build_configuration_profile
from culsma_driver_hamilton.interactors.device_setup_interactor import HamiltonDeviceSetupInteractor
from culsma_driver_hamilton.repositories.device_setup import FileHamiltonDeviceSetupRepository
from culsma_driver_hamilton.interactors.device_layout_interactor import HamiltonDeviceLayoutInteractor
from culsma_driver_hamilton.interactors.processing_interactor import HamiltonProcessingConfigurationInteractor
from culsma_driver_hamilton.interactors.motion_interactor import HamiltonMotionConfigurationInteractor
from culsma_driver_hamilton.translators.transfer import HamiltonTransferTranslator
from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonConfigurationSnapshotInteractor:
    def __init__(self, simulation_scope='station', *, local_vortex=False):
        self.simulation_scope = simulation_scope
        self.local_vortex = local_vortex

    def execute(self, path):
        profile = build_configuration_profile()
        configuration = HamiltonDeviceSetupInteractor(FileHamiltonDeviceSetupRepository(), profile).execute(path)
        return self.describe(configuration, profile)

    def transfer_assessor(self, path, revision):
        from culsma_driver_hamilton.interactors.aspiration_preflight_interactor import HamiltonAspirationPreflightInteractor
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
        return DeviceConfigurationSnapshot(
            configuration['device_id'], mode,
            HamiltonDeviceSetupInteractor.configuration_revision(configuration),
            (configuration['device_id'] + ':pipettor',), 'unverified',
            {tip_resource: len(tips['available_positions'])},
            HamiltonDeviceLayoutInteractor(profile).geometries(configuration['layout']), 1,
            capabilities,
            ExecutionFeedbackCapabilities(('operation', 'batch')),
            transfer_requirements=HamiltonTransferTranslator.accepted_requirements,
            supports_transfer=True, setup_required=True, simulation_scope=self.simulation_scope,
            motion_capabilities=HamiltonMotionConfigurationInteractor().capabilities(configuration),
            instrument_drivers=drivers,
            transfer_selection_capabilities=(('pipette_mix',) +
                (('centrifuge_supernatant',) if capabilities.get('centrifuge') else ()))
)
