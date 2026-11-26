"""Read a Hamilton device configuration; no credential interpretation or device IO."""
from pathlib import Path
import json


class FileHamiltonDeviceSetupRepository:
    def read(self, path):
        with Path(path).open('rb') as stream:
            content = stream.read(2000001)
        if len(content) > 2000000:
            raise ValueError('HAM_DEVICE_CONFIGURATION_TOO_LARGE')
        return json.loads(content)
