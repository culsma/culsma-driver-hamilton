"""Optional OS-host bridge. Importing the compiler never installs an executor."""
import hashlib
import json

from ..models import MethodPreparationError, PreparedHamiltonMethod
from ..remote_models import RemoteMethodClientPort, RemoteMethodRequest
from ..preparation import validate_method


class HamiltonRemoteMethodInteractor:
    """Submit a prepared, locally registered whole method; never split/retry it."""

    def __init__(self, client: RemoteMethodClientPort):
        self.client = client

    def request(self, prepared: PreparedHamiltonMethod, job_id, run_id, attempt_id):
        validate_method(prepared)
        identity = {"method_id": prepared.method_id, "entrypoint": prepared.entrypoint,
                    "files": {artifact.name: artifact.sha256 for artifact in prepared.artifacts}}
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return RemoteMethodRequest(job_id, run_id, attempt_id, prepared.method_id, digest)

    def registration(self, prepared, directory, executable, arguments):
        """Local commissioning data only; launcher arguments must be verified onsite."""
        validate_method(prepared)
        if (not isinstance(arguments, list) or not all(isinstance(arg, str) for arg in arguments)
                or "{entrypoint}" not in arguments):
            raise MethodPreparationError("HAM_LAUNCH_ARGUMENTS_INVALID", "Supply verified arguments with an entrypoint placeholder")
        return {"method_id": prepared.method_id, "directory": str(directory),
                "entrypoint": prepared.entrypoint,
                "files": {artifact.name: artifact.sha256 for artifact in prepared.artifacts},
                "executable": str(executable), "arguments": list(arguments)}

    def submit(self, request):
        return self.client.submit(request)

    def inspect(self, request):
        return self.client.inspect(request)

    def logs(self, request, offset=0):
        return self.client.logs(request, offset)
