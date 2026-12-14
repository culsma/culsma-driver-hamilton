"""Instrument-owned projection of processing operations into SDK commands."""
from time import sleep

from ...interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
from ...instruments.heater_shaker.parallel import HamiltonHHSParallelInteractor
from .plan import unsupported


class ProcessingCommand:
    planned_pickups = 0

    def __init__(self, phase):
        self.row, = phase
        self.method = self.row['kind']
        self.required_methods = () if self.method.endswith('_wait') else (self.method,)

    def verify_response(self, client, row, response):
        pass

    def send(self, client, receipts):
        row = dict(self.row, action=self.method, status='unknown')
        receipts.append(row)
        if self.required_methods:
            response = getattr(client, self.method)(**self.row['arguments'])
            row.update(return_status=response.return_status, return_code=response.return_code,
                       command_id=response.id)
            if not response.success:
                raise ValueError(f'SDK did not confirm {self.method}')
            self.verify_response(client, row, response)
        else:
            sleep(self.row['seconds'])
            row.update(source='simulation_clock')
        row.update(status='returned')
        return 0


class PlateTransport(ProcessingCommand):
    operation_kinds = ()
    instrument_drivers = {}
    kinds = ('iswap_transport', 'core_transport')
    evidence_key = 'plate_transport'

    def __init__(self, phase):
        super().__init__(phase)
        self.required_methods += ('get_labware_location',)

    def verify_response(self, client, row, response):
        arguments = row['arguments']
        status = client.get_labware_location(labware_name=arguments['labware_name'])
        location = status.return_parameters
        row.update(simulated_carrier=location.carrier, simulated_site=location.site,
                   location_command_id=status.id)
        if not status.success or (location.carrier, location.site) != (arguments['carrier'], arguments['site']):
            raise ValueError('SDK deck does not confirm the requested plate destination')

    @staticmethod
    def move(context, step, plate, destination):
        grip = context.station.grips.get(plate)
        sites = [p for p in context.layout.placements if p.name == destination]
        if not grip or len(sites) != 1 or not sites[0].parent or not sites[0].site:
            unsupported(f'Cannot resolve SDK grip and destination for {plate} to {destination}')
        site, = sites
        return [dict(kind=grip.method, step_id=step, destination=destination,
                     arguments=dict(labware_name=plate, carrier=site.parent, site=site.site,
                                    grip_height_above_bottom=grip.height_above_bottom))]


class PassiveMagnet(ProcessingCommand):
    operation_kinds = ('magnetic_separation', 'magnetic_release')
    instrument_drivers = {'magnet': ('magnetic_separation',)}
    kinds = ('magnet_wait',)
    evidence_key = 'magnet'

    @staticmethod
    def project_block(block, context):
        settings = context.modules['magnet']
        phases = []
        for op, kind in block:
            intent = op.intent
            plate = HamiltonProcessingLabwareInteractor().select(intent.targets, op.bindings,
                settings['labware'], 'HAM_MAGNETIC_TARGET_UNSUPPORTED')
            dock = kind == 'magnetic_separation'
            endpoint = settings['endpoint'] if dock else plate
            phases.append(PlateTransport.move(context, intent.step_id, plate, endpoint))
            if dock:
                phases.append([dict(kind='magnet_wait', step_id=intent.step_id, labware=plate,
                    module_id=settings['module_id'],
                    seconds=float(context.clock.seconds(intent.duration_seconds, intent.step_id)))])
        return phases


class HeaterShaker(ProcessingCommand):
    operation_kinds = ('hhs',)
    instrument_drivers = {'shaker': ('thermal_hold', 'orbital_shake')}
    kinds = ('hhs_stop_shaker', 'hhs_stop_temp_control', 'hhs_set_plate_lock',
             'hhs_start_temp_control', 'hhs_wait_for_temp_control', 'hhs_start_shaker', 'hhs_wait')
    evidence_key = 'shaker'

    def __init__(self, phase):
        super().__init__(phase)
        if self.required_methods:
            self.required_methods += ('hhs_get_device_ids',)

    def track_stops(self, pending):
        """Arm before start (its reply can be lost), disarm before sending a normal stop."""
        for start, stop in (('hhs_start_shaker', 'hhs_stop_shaker'),
                            ('hhs_start_temp_control', 'hhs_stop_temp_control')):
            if self.method not in (start, stop):
                continue
            device = self.row['arguments']['device_id']
            key = (device, stop)
            if self.method == start:
                pending[key] = ProcessingCommand([dict(self.row, kind=stop, arguments=dict(device_id=device))])
            else:
                pending.pop(key, None)

    def verify_session(self, client, checks):
        if not self.required_methods:
            return
        if not any(c['action'] == 'hhs_get_device_ids' for c in checks):
            response = client.hhs_get_device_ids()
            ids = [d.device_id for d in response.return_parameters.device_ids]
            checks.append(dict(action='hhs_get_device_ids', command_id=response.id,
                               device_ids=ids, return_code=response.return_code))
            if not response.success:
                unsupported('Could not read registered SDK heater shakers')
        devices = next(c['device_ids'] for c in checks if c['action'] == 'hhs_get_device_ids')
        if devices.count(self.row['arguments']['device_id']) != 1:
            unsupported('SDK heater shaker is missing or ambiguous')

    def verify_response(self, client, row, response):
        if self.method == 'hhs_set_plate_lock':
            result = response.return_parameters
            if ('plate_lock_status' not in result.model_fields_set
                    or result.plate_lock_status != row['arguments']['lock']):
                raise ValueError('Missing or inconsistent SDK plate lock receipt')

    @classmethod
    def project_block(cls, block, context):
        ops, kinds = zip(*block)
        waves = HamiltonHHSParallelInteractor().waves(ops, kinds, context.modules)
        groups = {w.indices[0]: w.indices for w in waves}
        phases = []
        i = 0
        while i < len(ops):
            indices = groups.get(i, (i,))
            phases.extend(cls.wave([ops[j].intent for j in indices], context))
            i += len(indices)
        return phases

    @staticmethod
    def wave(intents, context):
        settings = context.modules['hhs']
        groups = [[] for _ in range(7)]
        load, heat, ready, start, wait, stop, unload = groups
        for intent in intents:
            step = intent.step_id
            s = settings['step_settings'][step]
            plate = settings['step_labware'][step]
            device = context.station.hhs_devices.get(s['module_id'])
            if device is None:
                unsupported(f"No registered SDK heater shaker for {s['module_id']}")

            def command(method, **arguments):
                return [dict(kind='hhs_' + method, step_id=step, module_id=s['module_id'],
                             labware=plate, arguments=dict(device_id=device, **arguments))]

            if s['loading'] == 'robot_transport_simulation':
                load.append(PlateTransport.move(context, step, plate, s['transport_endpoint']))
                unload.append(PlateTransport.move(context, step, plate, plate))
            load.extend([command('stop_shaker'), command('stop_temp_control'),
                         command('set_plate_lock', lock=True)])
            conditions = getattr(intent, 'environment_conditions', ())
            temperature = conditions[0].value if conditions else getattr(intent, 'temperature_celsius', None)
            if temperature is not None:
                heat.append(command('start_temp_control', temperature=float(temperature)))
                ready.append(command('wait_for_temp_control'))
            if intent.capability == 'orbital_shake':
                start.append(command('start_shaker', speed=intent.rate_rpm))
                stop.append(command('stop_shaker'))
            if temperature is not None:
                stop.append(command('stop_temp_control'))
            stop.append(command('set_plate_lock', lock=False))
        # The existing wave planner groups only siblings with equal durations.
        first = intents[0]
        wait.append([dict(kind='hhs_wait', step_id=first.step_id,
                          members=[dict(step_id=i.step_id) for i in intents],
                          seconds=float(context.clock.seconds(first.duration_seconds, first.step_id)))])
        return [phase for group in groups for phase in group]
