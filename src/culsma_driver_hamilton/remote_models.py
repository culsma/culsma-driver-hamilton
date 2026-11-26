from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RemoteMethodRequest:
    job_id: str
    run_id: str
    attempt_id: str
    method_id: str
    bundle_sha256: str


class RemoteMethodClientPort(Protocol):
    def submit(self, request): ...
    def inspect(self, request): ...
    def logs(self, request, offset=0, limit=65536): ...


class HamiltonAgentClientPort(RemoteMethodClientPort, Protocol):
    def inspect_operation(self, attempt_id): ...
    def cancel(self, request): ...
    def station(self): ...
    def wait(self, request, timeout=30, interval=0.1): ...
