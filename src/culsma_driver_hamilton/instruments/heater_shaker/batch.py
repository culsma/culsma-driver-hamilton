"""HeaterShakerBatchAction: native processing commands owned by the instrument."""
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
from .sequence import HeaterShakerLoad, HeaterShakerSequence
from .method import HeaterShakerHsl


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
        if hhs_pool:
            body += [f'Trace("[CULSMA_HHS] module=",{hsl_string(s["module_id"])});']
            body += HamiltonHHSPoolInteractor().prelude(s, execution)
            if waves:
                body += ['hhsActiveIds.SetSize(0);', 'hhsActiveIds.AddAsLast(hhsSelected);']
        load = HeaterShakerLoad.from_intent(intent, context.settings, getattr(device, 'convert_shaking_intent', None))
        intervals = device.heater_shaker.emitter.timer_segments(intent.duration_seconds)
        actions = HeaterShakerSequence.plan((load,), intervals)
        body += HeaterShakerHsl.render(actions, simulation_clock, deck_transport)
        if hhs_pool:
            body += ['HamiltonHeaterShaker3G::Terminate(); hhsOpen=hslFalse;']
            if waves:
                body += ['hhsActiveIds.SetSize(0);']
        return body
