"""HeaterShakerBatchAction: native processing commands owned by the instrument."""
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string, hsl_number


class HeaterShakerBatchAction:
    def report(self, context):
        return {'module_assignments': {step: settings['module_id']
            for step, settings in context.settings.get('step_settings', {}).items()}}

    def render(self, intent, context):
        device = context.device
        execution, simulation_clock = context.execution, context.clock
        deck_transport = context.transport
        body = []
        from .pool import HamiltonHHSPoolInteractor
        hhs_steps = context.settings.get('step_settings', {})
        hhs_pool = isinstance(device.configuration.get('processing', {}).get('hhs'), list)
        waves = context.parallel_waves
        plate = context.settings['step_labware'][intent.step_id]
        body += [f'Trace("[CULSMA_LOAD] hhs plate=",{hsl_string(plate)});']
        s = hhs_steps.get(intent.step_id, context.settings)
        plate = context.settings['step_labware'][intent.step_id]
        exchange = s['loading'] == 'robot_transport_simulation'
        if hhs_pool:
            body += [f'Trace("[CULSMA_HHS] module=",{hsl_string(s["module_id"])});']
            body += HamiltonHHSPoolInteractor().prelude(s, execution)
            if waves:
                body += ['hhsActiveIds.SetSize(0);', 'hhsActiveIds.AddAsLast(hhsSelected);']
        if exchange:
            body += deck_transport.route(plate, s['transport_endpoint'])
        thermal = getattr(intent, 'capability', '') == 'thermal_hold'
        body += ['Check("STOP_SHAKER",HamiltonHeaterShaker3G::StopShaker(hhsSelected));',
                 'Check("STOP_HEAT",HamiltonHeaterShaker3G::StopTempCtrl(hhsSelected));',
                 'Check("LOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsSelected,hslTrue));']
        heating = thermal or device.convert_shaking_intent(intent).temperature_celsius is not None
        temperature = intent.temperature_celsius if thermal else device.convert_shaking_intent(intent).temperature_celsius
        if heating:
            body += [f'Check("HEAT",HamiltonHeaterShaker3G::StartTempCtrl(hhsSelected,{hsl_number(temperature)},hslFalse));',
                     'Check("WAIT_TEMPERATURE",HamiltonHeaterShaker3G::WaitForTempCtrl(hhsSelected));']
        if not thermal:
            body += [f'Check("SHAKE",HamiltonHeaterShaker3G::StartShaker(hhsSelected,{intent.rate_rpm}));']
        for segment in device.heater_shaker.emitter.timer_segments(intent.duration_seconds):
            body += [f'Check("TIMER",batchTimer.SetTimer({simulation_clock.seconds(segment, intent.step_id)}));',
                     'Check("WAIT_TIMER",batchTimer.WaitTimer(hslFalse));']
        if not thermal:
            body += ['Check("STOP",HamiltonHeaterShaker3G::StopShaker(hhsSelected));']
        if heating:
            body += ['Check("STOP",HamiltonHeaterShaker3G::StopTempCtrl(hhsSelected));']
        body += ['Check("UNLOCK",HamiltonHeaterShaker3G::SetPlateLock(hhsSelected,hslFalse));']
        if exchange:
            body += deck_transport.route(s['transport_endpoint'], plate)
        if hhs_pool:
            body += ['HamiltonHeaterShaker3G::Terminate(); hhsOpen=hslFalse;']
            if waves:
                body += ['hhsActiveIds.SetSize(0);']
        return body
