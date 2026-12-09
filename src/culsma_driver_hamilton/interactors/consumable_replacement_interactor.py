"""Optional stock port; only the explicitly selected bounded local model can replace tips."""
from hashlib import sha256
import json


class HamiltonConsumableReplacementInteractor:
    def __init__(self, configuration, backend):
        self.configuration, self.backend = configuration, backend

    def describe(self):
        c=self.configuration; tips=c['execution']['tips']
        supported=c['mode']=='simulation' and getattr(self.backend,'supports_tip_loads',False) and bool(tips['labware'])
        from culsma_driver_hamilton.instruments.pipetting.tips.inventory import HamiltonTipInventoryInteractor
        supported = supported and all(rack == tips['labware'] for rack, _ in HamiltonTipInventoryInteractor().addresses(tips))
        base={'supported':bool(supported),'device_id':c['device_id'],'mode':c['mode'],
              'resource_id':tips['labware'],'position_choices':list(tips['available_positions']),
              'scope':'Configured, independently modelled tip positions; no physical detection'}
        if not supported:return {**base,'reason':'This backend does not support acknowledged simulated tip-box replacement.'}
        stock=self.backend.tip_loads.snapshot(tips['labware'])
        revision=sha256(json.dumps({'configuration':c,'stock':stock},sort_keys=True).encode()).hexdigest()
        return {**base,'stock':stock,'revision':revision}

    def replace(self, request_id, expected_revision, positions):
        view=self.describe()
        if not view['supported'] or view['revision']!=expected_revision or not view['stock']['ready']:
            return {'request_id':request_id,'status':'rejected','error':'SUPPLY_PROFILE_STALE_OR_UNSUPPORTED'}
        if (not isinstance(positions,list) or not positions or len(set(positions))!=len(positions)
                or not set(positions)<=set(view['position_choices'])):
            return {'request_id':request_id,'status':'rejected','error':'SUPPLY_POSITIONS_INVALID'}
        return self.backend.tip_loads.replace(request_id,view['stock']['token'],view['resource_id'],positions)

    def receipt(self, request_id, token, resource):
        if not getattr(self.backend,'supports_tip_loads',False):return None
        return self.backend.tip_loads.receipt(request_id,token,resource)
