"""Preserve the planner's head, tip ownership, liquid class and well order."""
from ...instruments.pipetting.head_selection import HamiltonHeadSelection, pickup_strip
from .channels import PipettingReceipt
from .plan import unsupported


class Head96Command(PipettingReceipt):
    operation_kinds = ()
    instrument_drivers = {}
    kinds = ('mph96_tip_pickup', 'mph96_tip_eject', 'mph96_aspirate', 'mph96_dispense')
    evidence_key = 'pipetting'

    @staticmethod
    def project(phase, profile, rows, staged):
        cap = HamiltonHeadSelection().profile_for_tips(tuple(f for f, _ in phase.members), profile).head96
        for row in rows:
            kind = row['kind']
            row.update(kind='mph96_' + kind, head='mph96')
            if kind == 'tip_pickup':
                row['fresh_tip'] = (row['step_id'], row['stroke_id']) not in staged
                row['full_descent'] = bool(phase.full_pickup_positions)
            elif kind in ('aspirate', 'dispense'):
                row['liquid_class'] = cap.liquid_classes.get(row['liquid_class'], cap.liquid_class)

    @classmethod
    def from_station(cls, phase, station):
        return cls(phase, station.tip_pools)

    def __init__(self, phase, pools):
        self.commands = phase
        first = phase[0]
        self.action = first['kind'].removeprefix('mph96_')
        lanes = [r['channel'] for r in phase]
        positions = [r['position']['wellId'] for r in phase]
        if (lanes != sorted(set(lanes)) or not 1 <= lanes[0] <= lanes[-1] <= 96
                or any(r['kind'] != first['kind'] for r in phase)):
            unsupported('Invalid MPH96 lane selection')
        self.planned_pickups = 0
        if self.action == 'tip_eject':
            self.method, self.options = 'tip_eject_mph96', {}
        else:
            rack = first['position']['labwareId']
            if len(set(positions)) != len(positions) or any(
                    r['position']['labwareId'] != rack for r in phase):
                unsupported('MPH96 requires one distinct well per lane on a common labware')
            if self.action == 'tip_pickup':
                self.pickup(rack, pools, lanes, first['full_descent'])
                self.planned_pickups = sum(r['fresh_tip'] for r in phase)
            else:
                self.liquid(first, rack, positions)
        self.required_methods = (self.method,)
        if self.action == 'tip_pickup':
            self.required_methods += ('tip_pool_get_available_tips',)

    def verify_session(self, client, checks):
        if self.action != 'tip_pickup':
            return
        pool = self.options['tip_pool']
        rack = self.commands[0]['position']['labwareId']
        expected = [r['position']['wellId'] for r in self.commands]
        response = client.tip_pool_get_available_tips(tip_pool=pool)
        checks.append(dict(action='tip_pool_get_available_tips', pool=pool, rack=rack,
                           command_id=response.id, return_code=response.return_code))
        data = response.return_parameters
        active = [(name, state) for row in data.available_tips for name, state in row.items()
                  if state.count or state.positions]
        if (not response.success or data.total_available_tips != len(expected)
                or len(active) != 1 or active[0][0] != rack or active[0][1].count != len(expected)
                or active[0][1].positions != expected):
            unsupported(f'Current SDK tip pool {pool} does not match the planned rack and positions')

    def pickup(self, rack, pools, lanes, full_descent):
        # The pinned VENUS controller resolves partial pickups by tipPool.
        # Python's labware_id parameter alone does not establish a pool identity.
        from hamilton_venus.models.enums import MphPickupMode, MphPickupSide
        pool = pools.get(rack)
        if not pool:
            unsupported(f'MPH96 needs an SDK tip pool matching the selected positions on {rack}')
        self.options = dict(tip_pool=pool)
        if len(lanes) == 96:
            self.method = 'tip_pick_up_mph96'
            return
        strip = pickup_strip([lane - 1 for lane in lanes])
        if full_descent or not strip:
            unsupported('Sparse whole-head descent has no verified tip-pool equivalent')
        columns = strip == 'columns'
        first, last = (lanes[0]-1, lanes[-1]-1)
        if ((columns and first != 0 and last != 95)
                or (not columns and first % 8 != 0 and last % 8 != 7)):
            unsupported('An interior strip cannot be selected by an SDK pickup side')
        side = ((MphPickupSide.LEFT if first == 0 else MphPickupSide.RIGHT) if columns
                else (MphPickupSide.REAR if first == 0 else MphPickupSide.FRONT))
        self.method = 'tip_pick_up_mph96_partial'
        self.options.update(mode=MphPickupMode.COLUMNS if columns else MphPickupMode.ROWS,
                            count=len(lanes) // (8 if columns else 12), mph_pickup_side=side)

    def liquid(self, first, rack, positions):
        from hamilton_venus.models import MPH96AspirateSettings, MPH96DispenseSettings
        if any(c[k] != first[k] for c in self.commands for k in ('settings','volume_uL','liquid_class')):
            unsupported('MPH96 requires matching settings on every lane')
        q = first['settings']
        common = dict(capacitive_lld=q['capacitiveLLD'], liquid_following=q['liquidFollowing'],
                      submerge_depth=q['submergeDepth'], fixed_height=q['liquidHeight'],
                      mix_cycles=q['mixCycles'], mix_position=q['mixPosition'],
                      mix_volume=q['mixVolume'], air_transport_retract_dist=q['airTransportRetractDist'])
        self.method = self.action + '_mph96'
        self.options = dict(labware_id=rack, mph_pattern=positions, volume=first['volume_uL'])
        if self.action == 'aspirate':
            self.options.update(liquid_class=first['liquid_class'],
                settings=MPH96AspirateSettings(**common, aspirate_mode=q['aspirateMode']))
        else:
            self.options.update(settings=MPH96DispenseSettings(**common,
                dispense_mode=q['dispenseMode'], use_side_touch=q['sideTouch']))

    def send(self, client, receipts):
        self.observe(self.action, getattr(client, self.method), self.options, receipts)
        return self.planned_pickups
