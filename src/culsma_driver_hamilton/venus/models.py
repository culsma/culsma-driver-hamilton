from dataclasses import dataclass
from typing import Protocol


class VenusExecutionError(ValueError):
    def __init__(self, code: str, status: int = 409):
        self.code = code
        self.status = status
        super().__init__(code)


@dataclass(frozen=True)
class SubmitRequest:
    job_id: str
    run_id: str
    attempt_id: str
    method_id: str
    bundle_sha256: str


@dataclass(frozen=True)
class MethodDefinition:
    method_id: str
    bundle_sha256: str
    mode: str
    directory: str = ""
    entrypoint: str = ""
    files: tuple[tuple[str, str], ...] = ()
    venus_port: int = 0
    trace_directory: str = ""
    simulation_backend: str = "venus"
    physical_operation: str = ""


@dataclass(frozen=True)
class ExecutionResult:
    outcome: str
    diagnostic: str
    process_returncode: int | None = None


class MethodCatalogPort(Protocol):
    def get(self, method_id: str) -> MethodDefinition: ...
    def verify(self, method: MethodDefinition) -> None: ...


class ExecutionPort(Protocol):
    def execute(self, request: SubmitRequest, method: MethodDefinition) -> ExecutionResult: ...
    def logs(self, job_id: str, offset: int, limit: int) -> dict: ...
