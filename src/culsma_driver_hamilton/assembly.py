"""Composition only: assemble concrete catalog and method preparation port."""

from pathlib import Path
from .repositories.environment import FileHamiltonEnvironmentArtifactRepository
from .interactors.environment_configuration_interactor import HamiltonEnvironmentConfigurationInteractor
from culsma_driver_hamilton.instruments.pipetting.head96_reference import HamiltonHead96TipCycleInteractor, HamiltonHead96ReferenceMethodInteractor
from .catalog import BundledHamiltonMethodCatalog
from .preparation import HamiltonMethodPreparer
from .artifacts import HamiltonArtifactWriter
from .export import HamiltonMethodExportInteractor
from culsma_driver_hamilton.instruments.pipetting.compiler import HamiltonTransferCompiler
from culsma_driver_hamilton.instruments.pipetting.compilation_artifacts import HamiltonCompilationWriter
from culsma_driver_hamilton.instruments.pipetting.compilation_export import HamiltonTransferCompileInteractor
from culsma_driver_hamilton.instruments.pipetting.emission import HamiltonHslEmitter
from culsma_driver_hamilton.instruments.pipetting.actions import HamiltonTransferFragmentInteractor, HamiltonActionSerializationInteractor
from culsma_driver_hamilton.instruments.pipetting.catalog import select_pipetting_catalog
from culsma_driver_hamilton.instruments.pipetting.planning import HamiltonTransferTranslator
from .interactors.method_trace_interactor import HamiltonMethodTraceInteractor
from .repositories.method_trace import FileHamiltonTraceRepository


def build_method_preparer() -> HamiltonMethodPreparer:
    return HamiltonMethodPreparer(BundledHamiltonMethodCatalog())


def build_method_exporter() -> HamiltonMethodExportInteractor:
    return HamiltonMethodExportInteractor(build_method_preparer(), HamiltonArtifactWriter())


# Concrete dependency composition for the separate resolved-transfer compiler.


def build_transfer_compiler(pipetting_backend="venus_sdk") -> HamiltonTransferCompiler:
    return HamiltonTransferCompiler(HamiltonTransferTranslator(), HamiltonHslEmitter(HamiltonTransferFragmentInteractor(), HamiltonActionSerializationInteractor()), select_pipetting_catalog(pipetting_backend))


def build_transfer_exporter(pipetting_backend="venus_sdk") -> HamiltonTransferCompileInteractor:
    return HamiltonTransferCompileInteractor(build_transfer_compiler(pipetting_backend), HamiltonCompilationWriter())


# Environment composition: byte persistence is kept out of mapping Interactors.


def build_environment_configuration(directory: Path) -> HamiltonEnvironmentConfigurationInteractor:
    return HamiltonEnvironmentConfigurationInteractor(FileHamiltonEnvironmentArtifactRepository(directory))


def build_head96_reference_generator() -> HamiltonHead96ReferenceMethodInteractor:
    return HamiltonHead96ReferenceMethodInteractor(HamiltonHead96TipCycleInteractor())


def build_method_trace_reviewer() -> HamiltonMethodTraceInteractor:
    return HamiltonMethodTraceInteractor(FileHamiltonTraceRepository())


def build_layout_exporter(labware_root: Path | None = None):
    from .interactors.configuration_profile_interactor import HamiltonConfigurationProfileInteractor
    from .interactors.layout_export_interactor import HamiltonLayoutExportInteractor
    from .interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
    from .repositories.labware import BundledHamiltonLabwareRepository
    return HamiltonLayoutExportInteractor(BundledHamiltonLabwareRepository(),
        HamiltonNativeArchiveInteractor(), HamiltonConfigurationProfileInteractor().placement)


def build_configuration_profile():
    from .interactors.configuration_profile_interactor import HamiltonConfigurationProfileInteractor
    from .interactors.layout_import_interactor import HamiltonLayoutImportInteractor
    from .interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
    exporter = build_layout_exporter()
    profile = HamiltonConfigurationProfileInteractor(exporter)
    importer = HamiltonLayoutImportInteractor(HamiltonNativeArchiveInteractor(), profile.placement, exporter)
    return HamiltonConfigurationProfileInteractor(exporter, importer)


def build_program_bundle_preparer(pipetting_backend="venus_sdk"):
    from .interactors.bundle_layout_interactor import HamiltonBundleLayoutInteractor
    from culsma_driver_hamilton.instruments.pipetting.bundle import HamiltonProgramBundleInteractor
    return HamiltonProgramBundleInteractor(HamiltonBundleLayoutInteractor(build_layout_exporter()),
                                           build_transfer_compiler(pipetting_backend))
