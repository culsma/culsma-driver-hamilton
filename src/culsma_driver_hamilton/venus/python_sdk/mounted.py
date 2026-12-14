"""Use the existing Culsma travel functions inside the borrowed SDK simulator."""
from decimal import Decimal

from ...instruments.pipetting.traverse_models import PipetteTraverse
from .plan import unsupported


class MountedTravelCommand:
    operation_kinds = ()
    instrument_drivers = {}
    kinds = ('mounted_traverse', 'mounted_retract')
    required_methods = ('send_command',)
    planned_pickups = 0
    evidence_key = 'pipetting'
    action = 'culsma.mountedTravel'

    @staticmethod
    def project(rows, travel):
        if travel is None:
            return [rows]
        kind = rows[0]['kind']
        height = travel.action_height(kind)
        for row in rows:
            travel.validate_vantage_channel(row['channel'])

        def motion(name):
            return [dict({k: r[k] for k in ('step_id', 'stroke_id', 'channel', 'position', 'members', 'span')
                          if k in r}, kind=name, height_mm=height) for r in rows]

        phases = [rows]
        if travel.needs_approach(kind):
            phases.insert(0, motion('mounted_traverse'))
        if travel.needs_retraction(kind):
            phases.append(motion('mounted_retract'))
        return phases

    def __init__(self, phase):
        self.rows = sorted(phase, key=lambda row: row['channel'])
        self.kind = phase[0]['kind']
        height = phase[0]['height_mm']
        travel = PipetteTraverse(height, height)
        channels = set()
        self.params = dict(operation=self.kind, heightTenths=int(Decimal(str(height)) * 10))
        for row in self.rows:
            channel = row['channel']
            travel.validate_vantage_channel(channel)
            if row['kind'] != self.kind or row['height_mm'] != height or channel in channels:
                unsupported('Inconsistent mounted travel phase')
            channels.add(channel)
            if self.kind == 'mounted_traverse':
                self.params[f'labware{channel}'] = row['position']['labwareId']
                self.params[f'well{channel}'] = row['position']['wellId']
        self.params['mask'] = ''.join('1' if c in channels else '0' for c in range(1, 9))

    @classmethod
    def request(cls, client, params, evidence):
        response = client.send_command(category='Custom', action_name=cls.action, parameters=params)
        evidence.update(command_id=response.id, return_code=response.return_code)
        data = response.return_parameters
        if (not response.success or not isinstance(data, dict)
                or data.get('controller') != 'culsma_vantage_sim_v1'
                or data.get('operation') != params['operation']):
            raise ValueError('Unconfirmed Culsma mounted travel in the SDK simulator')
        evidence.update(status='returned', simulation=True)

    def verify_session(self, client, checks):
        from hamilton_venus import VantageClient
        if not isinstance(client, VantageClient) or client.simulate is not True:
            unsupported('Mounted travel requires a VANTAGE SDK simulator')
        if any(c['action'] == self.action for c in checks):
            return
        check = dict(action=self.action, status='unknown')
        checks.append(check)
        self.request(client, {'operation': 'check'}, check)

    def send(self, client, receipts):
        row = dict(action=self.kind, status='unknown', members=self.rows, step_id=self.rows[0]['step_id'],
                   height_mm=self.rows[0]['height_mm'], channel_mask=self.params['mask'])
        receipts.append(row)
        self.request(client, self.params, row)
        return 0
