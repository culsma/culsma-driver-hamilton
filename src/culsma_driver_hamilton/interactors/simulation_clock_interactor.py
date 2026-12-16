"""Explicit wall-clock compression for native control-flow simulation only."""
from decimal import Decimal

from ..models import MethodPreparationError
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string


class HamiltonSimulationClockInteractor:
    def __init__(self, configuration):
        from .processing_interactor import HamiltonProcessingConfigurationInteractor
        setting = configuration.get('simulation_clock')
        self.maximum = None
        if setting is not None:
            if (configuration.get('mode') not in ('simulation', 'physical')
                    or (configuration.get('mode') == 'simulation' and not HamiltonProcessingConfigurationInteractor.can_compose_method(configuration))
                    or not isinstance(setting, dict)
                    or set(setting) != {'mode', 'max_wait_seconds'}
                    or setting['mode'] != 'accelerated'
                    or type(setting['max_wait_seconds']) is not int
                    or not 1 <= setting['max_wait_seconds'] <= 60):
                raise MethodPreparationError('HAM_SIMULATION_CLOCK_INVALID',
                    'Accelerated clock requires a simulation batch and a 1-60 second wait cap')
            if configuration['mode'] == 'simulation':
                self.maximum = setting['max_wait_seconds']
        self.waits = []

    def seconds(self, requested, step_id):
        seconds = Decimal(str(requested))
        if not seconds.is_finite() or seconds <= 0:
            raise MethodPreparationError('HAM_SIMULATION_CLOCK_INVALID', 'Positive finite duration required')
        effective = min(seconds, Decimal(self.maximum)) if self.maximum is not None else seconds
        self.waits.append({'step_id': step_id, 'requested_seconds': float(seconds),
                           'wall_clock_seconds': float(effective)})
        return format(effective, 'f')

    def traces(self, step_id):
        if self.maximum is None:
            return []
        return [f'Trace({hsl_string("[CULSMA_SIMULATION_CLOCK] step=" + step_id + " requested_seconds=" + str(w["requested_seconds"]) + " wall_clock_seconds=" + str(w["wall_clock_seconds"]))});'
                for w in self.waits if w['step_id'] == step_id]

    def report(self):
        return {'mode': 'accelerated' if self.maximum is not None else 'real_time',
                'max_wait_seconds': self.maximum, 'waits': list(self.waits),
                'experimental_durations_modified': False,
                'real_time_duration_verified': False}
