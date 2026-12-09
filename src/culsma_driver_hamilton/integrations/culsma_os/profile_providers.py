"""Explicit offline composition only; not a registered device or App factory."""
from dataclasses import dataclass
from culsma_os.device_manager.instruments.interactors import SaveModuleProfileInteractor, ModuleCatalogueInteractor
from culsma_os.device_manager.instruments.selection import ProfileSelectionInteractor
from culsma_os.device_manager.instruments.sqlite_repository import SqliteModuleProfileRepository
from culsma_os.device_manager.instruments.pipetting.interactors import PipettingProfileInteractor
from culsma_os.device_manager.instruments.magnet.interactors import MagnetProfileInteractor, MagneticSeparationPreparationInteractor
from culsma_os.device_manager.instruments.centrifuge.interactors import CentrifugeProfileInteractor
from culsma_os.device_manager.instruments.temperature.interactors import TemperatureProfileInteractor
from culsma_os.device_manager.instruments.shaker.interactors import ShakerProfileInteractor
from culsma_os.device_manager.instruments.incubator.interactors import IncubatorProfileInteractor
from culsma_os.device_manager.instruments.plate_transport.interactors import PlateTransportProfileInteractor
from .interactors.module_methods import HamiltonModuleMethodInteractor


@dataclass(frozen=True)
class HamiltonModuleProfileServices:
    save: SaveModuleProfileInteractor
    magnet: MagnetProfileInteractor
    pipetting: PipettingProfileInteractor
    methods: HamiltonModuleMethodInteractor
    profiles: SqliteModuleProfileRepository
    separation: MagneticSeparationPreparationInteractor
    catalogue: ModuleCatalogueInteractor
    centrifuge: CentrifugeProfileInteractor
    temperature: TemperatureProfileInteractor
    shaker: ShakerProfileInteractor
    incubator: IncubatorProfileInteractor
    plate_transport: PlateTransportProfileInteractor


def build_module_profile_services(configuration, configuration_revision, layout_revision, connection, tokens):
    methods = HamiltonModuleMethodInteractor(configuration, configuration_revision, layout_revision)
    profiles = SqliteModuleProfileRepository(connection)
    selection = ProfileSelectionInteractor(profiles, methods)
    pipetting = PipettingProfileInteractor(methods, selection)
    magnet = MagnetProfileInteractor(methods, selection)
    separation = MagneticSeparationPreparationInteractor(magnet, methods)
    catalogue = ModuleCatalogueInteractor(tokens, methods, profiles)
    centrifuge = CentrifugeProfileInteractor(methods, selection)
    temperature = TemperatureProfileInteractor(methods, selection)
    shaker = ShakerProfileInteractor(methods, selection)
    incubator = IncubatorProfileInteractor(methods, selection)
    plate_transport = PlateTransportProfileInteractor(methods, selection)
    save = SaveModuleProfileInteractor(tokens, methods, profiles)
    return HamiltonModuleProfileServices(save, magnet, pipetting, methods, profiles, separation, catalogue, centrifuge, temperature, shaker, incubator, plate_transport)
