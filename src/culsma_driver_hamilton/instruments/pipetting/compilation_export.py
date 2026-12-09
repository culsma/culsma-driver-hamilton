"""Own the complete compile-and-export use case; IO adapter calls only execute."""
from pathlib import Path
from culsma_driver_hamilton.instruments.pipetting.compiler import HamiltonTransferCompiler
from culsma_driver_hamilton.instruments.pipetting.compilation_contracts import HamiltonCompilationOutput
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonTransferCompilationRequest


class HamiltonTransferCompileInteractor:
    def __init__(self, compiler: HamiltonTransferCompiler, writer: HamiltonCompilationOutput):
        self.compiler, self.writer = compiler, writer

    def execute(self, request: HamiltonTransferCompilationRequest, output_directory: Path) -> Path:
        result = self.compiler.compile(request.transfers, request.context, request.profile)
        return self.writer.write(result, output_directory)
