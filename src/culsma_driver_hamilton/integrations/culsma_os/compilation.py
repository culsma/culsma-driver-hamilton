"""Hamilton compilation has a distinct result; never pretends to execute."""


class HamiltonCompilationAdapter:

    def __init__(self, compiler):
        self.compiler = compiler

    def compile(self, request):
        return self.compiler.compile(
            request.transfers, request.context, request.profile
        )


from culsma_os.driver_framework.models import CompilationPort


class HamiltonCompilationInteractor:

    def __init__(self, port: CompilationPort):
        self.port = port

    def compile(self, request):
        from culsma_os.driver_framework.models import CompilationEvidence

        return CompilationEvidence(self.port.compile(request))

