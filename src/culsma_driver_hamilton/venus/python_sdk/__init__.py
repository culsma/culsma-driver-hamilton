"""Experimental official Python SDK binding, composed without a native HSL library catalog."""
from ...assembly import build_layout_exporter
from ...interactors.bundle_layout_interactor import HamiltonBundleLayoutInteractor
from ...instruments.pipetting.actions import HamiltonTransferFragmentInteractor
from ...instruments.pipetting.compiler import HamiltonTransferCompiler
from ...instruments.pipetting.planning import HamiltonTransferTranslator
from .plan import PythonSdkBundle, PythonSdkEmitter


class PythonSdkDependencies:
    def load(self):
        return ()


def build_sdk_compiler():
    return HamiltonTransferCompiler(HamiltonTransferTranslator(),
        PythonSdkEmitter(HamiltonTransferFragmentInteractor()), PythonSdkDependencies())


def build_sdk_bundle():
    return PythonSdkBundle(HamiltonBundleLayoutInteractor(build_layout_exporter()), build_sdk_compiler())
