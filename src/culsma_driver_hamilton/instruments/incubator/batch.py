"""IncubationBatchAction: native processing commands owned by the instrument."""
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string, hsl_number


class IncubationBatchAction:
    def report(self, context):
        if context.settings.get('loading') == 'robot_transport_simulation':
            return {'transport_profile': context.settings['transport_profile'],
                    'transport_simulated': context.execution.simulated}
        return {}

    def render(self, intent, context):
        device = context.device
        execution, simulation_clock = context.execution, context.clock
        deck_transport = context.transport
        body = []
        from .environment import HamiltonCytomatEnvironmentInteractor
        cy_exchange = context.settings.get('loading') == 'robot_transport_simulation'
        plate = context.settings['step_labware'][intent.step_id]
        body += [f'Trace("[CULSMA_LOAD] cytomat plate=",{hsl_string(plate)});']
        s = context.settings
        e = s['step_environments'][intent.step_id]
        if device.configuration['mode'] == 'physical':
            call = HamiltonCytomatEnvironmentInteractor().call('cytoId', intent.temperature_celsius, e)
        else:
            call = f'ThermoScientific_Cytomat_Interface::SetEnvironment(cytoId,{hsl_number(float(intent.temperature_celsius))},{hsl_number(float(e["humidity_percent"]))},{hsl_number(float(e["co2_percent"]))},{hsl_number(float(e["o2_percent"]))})'
        body += [f'Check("SET_ENVIRONMENT",{call});',
                 'Check("READ_ENVIRONMENT",ThermoScientific_Cytomat_Interface::GetEnvironment(cytoId,tn,ta,hn,ha,cn,ca,o2n,o2a));']
        if cy_exchange:
            body += [f'TRANSPORTCONTROLLER::IPG_DeckToCytomat(ML_STAR,{hsl_string(s["step_labware"][intent.step_id])});']
        body += [f'Check("STORE",ThermoScientific_Cytomat_Interface::StorePlateByPosition(cytoId,{s["stacker"]},{s["level"]},hslTrue));']
        for segment in device.incubation.emitter.timer_segments(intent.duration_seconds):
            body += [f'Check("TIMER",batchTimer.SetTimer({simulation_clock.seconds(segment, intent.step_id)}));',
                     'Check("WAIT_TIMER",batchTimer.WaitTimer(hslFalse));']
        body += [f'Check("RETRIEVE",ThermoScientific_Cytomat_Interface::GetPlateByPosition(cytoId,{s["stacker"]},{s["level"]},hslTrue));']
        if cy_exchange:
            body += [f'TRANSPORTCONTROLLER::IPG_CytomatToDeck(ML_STAR,{hsl_string(s["step_labware"][intent.step_id])});',
                     'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);']
        return body
