"""Developer fault probes on a detached loadout; no Agent or instrument access."""
from dataclasses import asdict
from pathlib import Path
import json
from .interactors import HamiltonTransferSimulationInteractor
from .models import DecodedAction, SimulationError
from ..interactors.fault_interactor import HamiltonFaultMappingInteractor


class HamiltonFaultTestInteractor:
    def __init__(self, loadout_path):
        self.loadout_path=Path(loadout_path)
        self.fault_mapper=HamiltonFaultMappingInteractor('simulation')

    def execute(self,scenario):
        if scenario not in {'tip_unavailable','liquid_insufficient','interrupted'}:
            raise ValueError('DEVELOPER_SCENARIO_INVALID')
        model=HamiltonTransferSimulationInteractor()
        profile,state=model.loadout(json.loads(self.loadout_path.read_text()))
        events=[]
        try:
            if scenario=='tip_unavailable':
                state.available_tips=[]
                model.apply(DecodedAction('tip_pickup','developer_probe',1,'unavailable-tip'),state,profile)
            elif scenario=='liquid_insufficient':
                location=next(iter(state.aliases))
                state.vessels[state.aliases[location]]['volume_uL']='0'
                state.tip_attached=True
                model.apply(DecodedAction('aspirate','developer_probe',1,location,profile.min_volume_uL),state,profile)
            else:
                location=state.available_tips[0]
                events.append(model.apply(DecodedAction('tip_pickup','developer_probe',1,location),state,profile))
                raise SimulationError('HAM_LOCAL_INJECTED_INTERRUPTION')
        except SimulationError as error:
            return {'mode':'simulation','configuration_revision':'developer-test','step_id':'developer-step',
                'outcome':'unknown' if events else 'rejected','consumed_resources':{},
                'payload':{'backend':{'diagnostic':error.code,'source':'developer_injection',
                    'action_results':events,'private_state':asdict(state)}}}
        raise ValueError('DEVELOPER_EXPECTED_FAULT_MISSING')
