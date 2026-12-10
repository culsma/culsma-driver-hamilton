"""Interpret identity-bound channel evidence, never estimate delivered volume."""
from hashlib import sha256
import json
from pathlib import Path
import re


def pipetting_success_status(contract, mode):
    if mode == 'simulation':
        return 'simulated'
    if any(action.get('aspiration_mode') == 'aspirate_all' for action in contract['actions']):
        return 'completed'
    if any(a.get('verification_status') == 'completed' for a in contract['actions']):
        return 'completed'  # Respect module evidence limits; do not promote them to measured volume.
    if contract['policy']['aspiration'] == 'mad_1000ul':
        return 'passed'
    levels = {action.get('liquid_level') for action in contract['actions'] if action['action'] == 'aspirate'}
    return 'liquid_level_checked' if levels == {'capacitive'} else 'completed'


class PipettingEvidenceInteractor:
    contract_name = 'pipetting-monitoring.json'

    def contract(self, method, method_path):
        digest = dict(method.files).get(self.contract_name)
        if digest is None:
            return None
        path = Path(method_path).parent / self.contract_name
        raw = path.read_bytes()
        if len(raw) > 1024 * 1024 or sha256(raw).hexdigest() != digest:
            raise ValueError('PIPETTING_CONTRACT_CHANGED')
        value = json.loads(raw)
        if (value.get('schema') != 'hamilton_pipetting_monitoring_v1'
                or type(value.get('enabled')) is not bool or not isinstance(value.get('actions'), list)
                or len(value['actions']) > 10000):
            raise ValueError('PIPETTING_CONTRACT_INVALID')
        return value

    def evaluate(self, contract, lines, mode):
        base = {'schema':'hamilton_pipetting_evidence_v1', 'volume_measured':False,
                'status':'not_monitored', 'actions':[], 'faults':[]}
        if contract is None or not contract['enabled']:
            return base
        expected = contract['actions']
        by_token = {a['token']:a for a in expected}
        if len(by_token) != len(expected) or not expected:
            raise ValueError('PIPETTING_CONTRACT_INVALID')
        phases = []
        for index, action in enumerate(expected):
            phase = action.get('phase', index)
            if not phases or phases[-1][0] != phase:
                phases.append((phase, []))
            phases[-1][1].append(action['token'])
        schedule = [(kind, token) for _, tokens in phases
                    for kind in ('BEGIN', 'RESULT') for token in tokens]
        begins, results, observations, faults, observed = [], [], [], [], []
        invalid = False
        for line in lines:
            if '[CULSMA_PIPETTING]' not in line:
                continue
            match = re.search(r'USER\s*:\s*Trace - complete;\s*\[CULSMA_PIPETTING\] (BEGIN|RESULT) ([0-9a-f]{24})(?: error=([0-9]+))?\s*$', line)
            if not match or match[2] not in by_token:
                invalid = True
                continue
            kind, token, error = match.groups()
            observed.append((kind, token))
            if kind == 'BEGIN':
                if error is not None:
                    invalid = True
                begins.append(token)
            else:
                if error is None:
                    invalid = True
                    continue
                results.append(token)
                row = {**by_token[token], 'main_error':int(error)}
                observations.append(row)
                if int(error):
                    faults.append(row)
        order = [a['token'] for a in expected]
        if observed != schedule[:len(observed)]:
            invalid = True
        status = ('invalid' if invalid else 'failed' if faults else 'incomplete' if results != order
                  else pipetting_success_status(contract, mode))
        return {**base, 'status':status, 'policy':contract['policy'], 'actions':observations,
                'faults':faults, 'interrupted_action':next((by_token[t] for t in begins if t not in results), None)}
