"""Instrument-owned projection of processing operations into SDK commands."""
from time import sleep

from ...instruments.magnet.sequence import MagnetMove, MagnetWait
from ...instruments.heater_shaker.sequence import HeaterShakerPhase as Phase, HeaterShakerSequence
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

    @classmethod
    def project_block(cls, block, context):
        sequences = context.modules['magnet']['sequences']
        return [cls.render(action, op.intent.step_id, context)
                for op, _ in block for action in sequences[op.intent.step_id]]

    @staticmethod
    def render(action, step, context):
        if isinstance(action, MagnetMove):
            return PlateTransport.move(context, step, action.plate, action.destination)
        if isinstance(action, MagnetWait):
            return [dict(kind='magnet_wait', step_id=step, labware=action.plate,
                         module_id=action.module_id,
                         seconds=float(context.clock.seconds(action.seconds, step)))]
        raise TypeError(type(action).__name__)


class HeaterShaker(ProcessingCommand):
    operation_kinds = ('hhs',)
    instrument_drivers = {'shaker': ('thermal_hold', 'orbital_shake')}
    methods = {
        Phase.STOP_SHAKER_BEFORE: 'hhs_stop_shaker', Phase.STOP_SHAKER: 'hhs_stop_shaker',
        Phase.STOP_HEAT_BEFORE: 'hhs_stop_temp_control', Phase.STOP_HEAT: 'hhs_stop_temp_control',
        Phase.LOCK: 'hhs_set_plate_lock', Phase.UNLOCK: 'hhs_set_plate_lock',
        Phase.START_HEAT: 'hhs_start_temp_control', Phase.WAIT_TEMPERATURE: 'hhs_wait_for_temp_control',
        Phase.START_SHAKER: 'hhs_start_shaker',
    }
    kinds = (*dict.fromkeys(methods.values()), 'hhs_wait')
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
        phases = []
        for loads, duration in HamiltonHHSParallelInteractor().groups(block, context.modules):
            actions = HeaterShakerSequence.plan(loads, (duration,))
            phases.extend(cls.render(actions, loads, context))
        return phases

    @classmethod
    def render(cls, actions, loads, context):
        # The simulator has one wall clock for the group, no per-device timer handles.
        for action in actions:
            load, phase = action.load, action.phase
            if phase in (Phase.LOAD, Phase.UNLOAD):
                if action.route is not None:
                    yield PlateTransport.move(context, load.step_id, load.plate, action.route[1])
            elif phase == Phase.START_HOLD:
                continue
            elif phase == Phase.WAIT_HOLD:
                if load.step_id == loads[0].step_id:
                    yield [dict(kind='hhs_wait', step_id=load.step_id,
                                members=[dict(step_id=item.step_id) for item in loads],
                                seconds=float(context.clock.seconds(action.seconds, load.step_id)))]
            else:
                device = context.station.hhs_devices.get(load.module_id)
                if device is None:
                    unsupported(f"No registered SDK heater shaker for {load.module_id}")
                arguments = dict(device_id=device)
                if phase in (Phase.LOCK, Phase.UNLOCK):
                    arguments['lock'] = phase == Phase.LOCK
                elif phase == Phase.START_HEAT:
                    arguments['temperature'] = float(load.temperature)
                elif phase == Phase.START_SHAKER:
                    arguments['speed'] = load.speed
                yield [dict(kind=cls.methods[phase], step_id=load.step_id, module_id=load.module_id,
                            labware=load.plate, arguments=arguments)]
