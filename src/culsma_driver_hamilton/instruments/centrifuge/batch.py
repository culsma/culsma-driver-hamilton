"""CentrifugeBatchAction: native processing commands owned by the instrument."""
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string, hsl_number


class CentrifugeBatchAction:
    def report(self, context):
        from copy import deepcopy
        if context.settings.get('transport_profile') != 'native_instance_exchange_v1':
            return {}
        cycles = context.settings['cycles']
        loading = {'cycles': deepcopy(cycles), 'return_to_source': True, 'mass_measured': False}
        first = next(iter(cycles.values()))
        if all(cycle == first for cycle in cycles.values()):
            loading.update(deepcopy(first))
        return {'centrifuge_loading': loading}

    def render(self, intent, context):
        device = context.device
        execution, simulation_clock = context.execution, context.clock
        deck_transport = context.transport
        body = []
        has_motion = context.motion_present
        hig_exchange = context.settings.get('transport_profile') == 'native_instance_exchange_v1'
        plate = context.settings['cycles'][intent.step_id]['buckets']['0']
        body += [f'Trace("[CULSMA_LOAD] hig plate=",{hsl_string(plate)});']
        s = context.settings
        buckets = s['cycles'][intent.step_id]['buckets']
        if not has_motion:
            body += ['HomeEmpty();']
        if hig_exchange:
            if '1' in buckets:
                from culsma_driver_hamilton.instruments.centrifuge.balance import HamiltonCentrifugeBalanceInteractor
                body += HamiltonCentrifugeBalanceInteractor().load(buckets['1'], 1)
            body += ['Stopped(); HiGCheck("OPEN_FOR_LOAD",HSLHiGCentrifugeLib::OpenShield(0));',
                f'TRANSPORTCONTROLLER::IPG_DeckToCentrifuge(ML_STAR,{hsl_string(buckets["0"])});',
                'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);']
        body += ['Stopped(); HiGCheck("CLOSE_FOR_SPIN",HSLHiGCentrifugeLib::CloseShield());',
                 f'HiGCheck("SPIN_AND_WAIT",HSLHiGCentrifugeLib::SpinAndWait({hsl_number(intent.drive_value)},{s["acceleration_percent"]},{s["deceleration_percent"]},{simulation_clock.seconds(intent.duration_seconds, intent.step_id)}));',
                 'Stopped(); HiGCheck("CHECK_SPIN_ERROR",HSLHiGCentrifugeLib::CheckSpinError(spinError));']
        if hig_exchange:
            body += ['HiGCheck("OPEN_FOR_UNLOAD",HSLHiGCentrifugeLib::OpenShield(0));',
                f'TRANSPORTCONTROLLER::IPG_CentrifugeToDeck(ML_STAR,{hsl_string(buckets["0"])});',
                'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);',
                'HiGCheck("CLOSE_AFTER_UNLOAD",HSLHiGCentrifugeLib::CloseShield());']
            if '1' in buckets:
                body += HamiltonCentrifugeBalanceInteractor().unload(buckets['1'], 1)
        return body
