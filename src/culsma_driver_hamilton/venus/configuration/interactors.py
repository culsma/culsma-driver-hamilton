import hashlib
import json
import re
from pathlib import Path

from ..models import VenusExecutionError, MethodDefinition


class MethodCatalogInteractor:
    def __init__(self, artifacts, configuration, generated):
        self.artifacts = artifacts
        if (not isinstance(configuration, dict)
                or not {"schema", "allow_physical_execution", "methods"} <= set(configuration)
                or set(configuration) - {"schema", "allow_physical_execution", "methods", "allow_venus_simulation", "venus"}
                or configuration["schema"] != "culsma_hamilton_venus_v1"
                or type(configuration["allow_physical_execution"]) is not bool
                or not isinstance(configuration["methods"], list)):
            raise VenusExecutionError("CONFIGURATION_INVALID", 400)
        self.allow_physical_execution = configuration["allow_physical_execution"]
        self.allow_venus_simulation = configuration.get('allow_venus_simulation', False)
        if type(self.allow_venus_simulation) is not bool:
            raise VenusExecutionError('CONFIGURATION_INVALID', 400)
        self.methods = tuple(self.parse_method(value) for value in configuration["methods"])
        if len({method.method_id for method in self.methods}) != len(self.methods):
            raise VenusExecutionError("METHOD_ID_CONFLICT", 400)
        self.generated = generated
        self.generated_route = self.venus_route(configuration)

    def venus_route(self, configuration):
        if "venus" in configuration:
            value = configuration["venus"]
            if (not isinstance(value, dict) or set(value) != {"port", "trace_directory"}
                    or type(value["port"]) is not int or not 1 <= value["port"] <= 65535
                    or not isinstance(value["trace_directory"], str)
                    or not Path(value["trace_directory"]).is_absolute()):
                raise VenusExecutionError("STATION_VENUS_CONFIGURATION_INVALID", 400)
            return value["port"], value["trace_directory"]
        # Keep installed configurations with one unambiguous VENUS route working.
        legacy = {(method.venus_port, method.trace_directory) for method in self.methods if method.venus_port}
        return next(iter(legacy)) if len(legacy) == 1 else None

    @property
    def generated_modes(self):
        if self.generated_route is None:
            return []
        return [mode for mode, enabled in (
            ("simulation", self.allow_venus_simulation), ("physical", self.allow_physical_execution)
        ) if enabled]

    def parse_method(self, value):
        if isinstance(value, dict) and value.get('mode') == 'physical':
            return self.parse_physical(value)
        if isinstance(value, dict) and value.get('mode') == 'simulation':
            return self.parse_simulation(value)
        raise VenusExecutionError('METHOD_CONFIGURATION_INVALID', 400)

    def parse_physical(self, value):
        from dataclasses import replace
        if value.get('operation') == 'initialize':
            return self.parse_initialization(value)
        if value.get('backend', 'venus') != 'venus' or 'operation' in value:
            raise VenusExecutionError('METHOD_CONFIGURATION_INVALID', 400)
        # The same registered VENUS method can run in either mode. Only the
        # initialize-only convenience command has a special method contract.
        native = {key: item for key, item in value.items() if key != 'backend'}
        method = self.parse_simulation(native)
        return replace(method, mode='physical', physical_operation='execute')

    def parse_initialization(self, value):
        from dataclasses import replace
        from ..initialization.contract import InitializationContract
        if value.get('operation') != 'initialize' or value.get('backend') != 'venus':
            raise VenusExecutionError('PHYSICAL_OPERATION_UNSUPPORTED', 400)
        simulation = {key:item for key,item in value.items() if key not in {'operation','backend'}}
        simulation['mode'] = 'simulation'
        identity = {key:value[key] for key in ('method_id','entrypoint','files','mode','backend','operation')}
        digest = hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        method = replace(self.parse_simulation(simulation), mode='physical', physical_operation='initialize', bundle_sha256=digest)
        try: InitializationContract.verify(method)
        except ValueError as error: raise VenusExecutionError(str(error),400) from error
        return method

    def parse_simulation(self, value):
        common={'method_id','directory','entrypoint','files','mode'}
        required=common|{'venus_port','trace_directory'}
        if (set(value)!=required
                or any(not isinstance(value[key], str) or not value[key] for key in ('method_id','directory','entrypoint'))
                or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', value['method_id']) is None
                or (type(value['venus_port']) is not int or not 1 <= value['venus_port'] <= 65535
                    or not isinstance(value['trace_directory'],str) or not value['trace_directory'])
                or not isinstance(value['files'], dict) or not value['files']
                or not value['entrypoint'].endswith('.hsl') or '/' in value['entrypoint']
                or value['entrypoint'] not in value['files']):
            raise VenusExecutionError('SIMULATION_CONFIGURATION_INVALID', 400)
        for name, digest in value['files'].items():
            if (not isinstance(name, str) or not name or any(c in name for c in '\\:')
                    or any(part in ('', '.', '..') for part in name.split('/'))
                    or name.endswith(('.', ' '))
                    or not isinstance(digest, str) or re.fullmatch(r'[a-f0-9]{64}', digest) is None):
                raise VenusExecutionError('METHOD_FILE_INVALID', 400)
        if len({name.casefold() for name in value['files']}) != len(value['files']):
            raise VenusExecutionError('METHOD_FILE_INVALID', 400)
        identity = {key: value[key] for key in ('method_id', 'entrypoint', 'files')}
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        return MethodDefinition(value['method_id'], digest, 'simulation', value['directory'], value['entrypoint'],
                                tuple(sorted(value['files'].items())), venus_port=value['venus_port'],
                                trace_directory=value['trace_directory'])

    def get(self, method_id):
        for method in self.methods:
            if method.method_id == method_id:
                return method
        if self.generated_route is not None:
            manifest = self.generated.read(method_id)
            port, trace = self.generated_route
            value = {**manifest, "method_id": method_id, "directory": str(self.generated.directory(method_id)),
                     "venus_port": port, "trace_directory": trace}
            return self.parse_method(value)
        raise VenusExecutionError("METHOD_NOT_REGISTERED", 404)

    @property
    def physical_completion_supported(self):
        return "physical" in self.generated_modes or self.allow_physical_execution and any(
            method.mode == 'physical' and method.physical_operation in ('initialize', 'execute')
            for method in self.methods)

    def verify(self, method):
        if method.mode == 'simulation':
            if not self.allow_venus_simulation:
                raise VenusExecutionError('SIMULATION_EXECUTION_DISABLED')
            if (not Path(method.directory).is_absolute() or
                    not Path(method.trace_directory).is_absolute()):
                raise VenusExecutionError('METHOD_PATH_NOT_ABSOLUTE', 400)
            for name, digest in method.files:
                if not self.artifacts.verify_method_file(Path(method.directory), name, digest):
                    raise VenusExecutionError('METHOD_FILE_IDENTITY_MISMATCH')
            return
        if method.physical_operation in ('initialize', 'execute'):
            from ..initialization.contract import InitializationContract
            if not self.allow_physical_execution:
                raise VenusExecutionError('PHYSICAL_EXECUTION_DISABLED')
            if method.physical_operation == 'initialize':
                InitializationContract.verify(method)
            if not Path(method.directory).is_absolute() or not Path(method.trace_directory).is_absolute():
                raise VenusExecutionError('METHOD_PATH_NOT_ABSOLUTE',400)
            for name,digest in method.files:
                if not self.artifacts.verify_method_file(Path(method.directory),name,digest):
                    raise VenusExecutionError('METHOD_FILE_IDENTITY_MISMATCH')
            return
        raise VenusExecutionError('METHOD_CONFIGURATION_INVALID', 400)
