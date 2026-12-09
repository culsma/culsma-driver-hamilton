"""Translate the selected execution mode into vendor parameters, without routing."""
from dataclasses import dataclass
from .models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string


@dataclass(frozen=True)
class HamiltonExecutionContext:
    mode: str

    def __post_init__(self):
        if self.mode not in ('simulation', 'physical'):
            raise MethodPreparationError('HAM_MODE_INVALID', 'Explicit execution mode required')

    @property
    def simulated(self):
        return self.mode == 'simulation'

    @property
    def hsl_simulation(self):
        return 'hslTrue' if self.simulated else 'hslFalse'

    def guard(self, simulation_error='EXECUTION_MODE_MISMATCH'):
        code = simulation_error if self.simulated else 'EXECUTION_MODE_MISMATCH'
        if code not in ('EXECUTION_MODE_MISMATCH', 'SIMULATION_REQUIRED', 'SIMULATION_MODE_REQUIRED'):
            raise ValueError('HAM_MODE_DIAGNOSTIC_INVALID')
        return ('if(GetSimulationMode()!=' + str(int(self.simulated)) +
                ') { Trace("[CULSMA] BODY_ERROR ' + code + '"); abort; }')

    def hig_connection(self, adapter_id):
        if not isinstance(adapter_id, str) or not adapter_id.isdecimal():
            raise MethodPreparationError('HAM_HIG_ADAPTER_INVALID', 'Numeric configured adapter ID required')
        name = 'CulsmaHiGSimulation' if self.simulated else 'CulsmaHiG'
        return f'HSLHiGCentrifugeLib::Connect("{name}",{hsl_string(adapter_id)},{self.hsl_simulation},firmware)'

    def cytomat_port(self, settings):
        # Old simulation-only port remains usable for simulation, never as a hardware address.
        port = settings.get('com_port')
        if port is None and self.simulated:
            port = settings.get('simulation_com_port')
        if type(port) is not int or not 1 <= port <= 256:
            raise MethodPreparationError('HAM_CYTOMAT_CONNECTION_REQUIRED', 'Configure the Cytomat COM port in station settings')
        return port

    def fidelity(self):
        return 'vendor_control_flow_only' if self.simulated else 'vendor_execution'
