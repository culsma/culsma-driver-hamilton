"""Physical Cytomat setpoints: documented decimal wire format, explicit ACKs.

The installed OEM SetEnvironment uses FStr (5.000000). The commissioned C5
rejects that CO2 command with er 10 but accepts ll:ic 05.0. Keep the OEM
connection, readiness and transport lifecycle; use its public firmware API.
"""
from decimal import Decimal
from math import isfinite

from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonCytomatEnvironmentInteractor:
    def format_setpoint(self, value):
        if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 100:
            raise MethodPreparationError('HAM_CYTOMAT_SETPOINT_INVALID', 'Finite setpoint from 0 to 100 required')
        number = Decimal(str(value))
        if number != number.quantize(Decimal('0.1')):
            raise MethodPreparationError('HAM_CYTOMAT_SETPOINT_PRECISION', 'Cytomat physical setpoints require 0.1 resolution; no automatic rounding')
        return format(number, '04.1f')

    def call(self, module, temperature, environment):
        if module not in ('moduleId', 'cytoId'):
            raise ValueError('Unknown Cytomat module variable')
        values = (temperature, *(environment[k] for k in ('humidity_percent', 'co2_percent', 'o2_percent')))
        arguments = ','.join('"'+self.format_setpoint(v)+'"' for v in values)
        return f'CytomatSetEnvironment({module},{arguments})'

    def source_lines(self):
        return [
            'function CytomatEnvironmentCommand(variable id,variable command) variable {',
            '  variable returned(hslFalse); string reply("");',
            '  Trace("[CULSMA_CYTOMAT_ENV] command=",command);',
            '  returned=ThermoScientific_Cytomat_Interface::SendFirmwareCommand(id,command,hslFalse,reply);',
            '  Trace("[CULSMA_CYTOMAT_ENV] returned=",returned," reply=",reply);',
            '  if(returned!=hslTrue) { return(hslFalse); }',
            '  if((reply.Find("ok ")!=0)||(reply.GetLength()!=5)) {',
            '    Trace("[CULSMA_CYTOMAT_ENV] command_rejected=",command," raw=",reply);',
            '    return(hslFalse);',
            '  }',
            '  return(hslTrue);',
            '}',
            'function CytomatSetEnvironment(variable id,variable temperature,variable humidity,variable co2,variable oxygen) variable {',
            '  if(!CytomatEnvironmentCommand(id,"ll:it "+temperature)) return(hslFalse);',
            '  if(!CytomatEnvironmentCommand(id,"ll:ih "+humidity)) return(hslFalse);',
            '  if(!CytomatEnvironmentCommand(id,"ll:ic "+co2)) return(hslFalse);',
            '  if(!CytomatEnvironmentCommand(id,"ll:io "+oxygen)) return(hslFalse);',
            '  return(hslTrue);',
            '}',
        ]
