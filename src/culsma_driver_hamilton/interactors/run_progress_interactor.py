"""Resolve reported method markers to the frozen operation requests."""


class HamiltonRunProgressInteractor:
    @staticmethod
    def proposed_restart(receipt, report):
        """Map one stopped method to a candidate, never to a completion receipt."""
        steps = receipt.get('stopped_steps')
        if (not isinstance(steps, dict) or receipt.get('stop_observed') is not True
                or receipt.get('final_run_state') != 0 or receipt.get('start_requests') != 1
                or receipt.get('diagnostic') not in ('VENUS_PIPETTING_FAILED', 'VENUS_METHOD_ABORTED',
                                                     'VENUS_PIPETTING_UNVERIFIED', 'VENUS_CENTRIFUGE_UNVERIFIED')):
            return None
        closed, active = steps.get('returned'), steps.get('interrupted')
        if not (isinstance(closed, list) and closed and isinstance(active, list) and active):
            return None
        requests = report.get('requests', [])
        names = [str(r['intent']['producer_step_id']) + '/condition-release'
                 if r['kind'] == 'magnetic_release' else r['step_id'] for r in requests]
        if (len(set(names)) != len(names) or names[:len(closed)+len(active)] != closed + active
                or [r['step_id'] for r in requests] != report.get('member_step_ids')):
            return None
        return {'state': 'stopped', 'evidence_ref': receipt['trace_sha256'],
                'returned_step_ids': report['member_step_ids'][:len(closed)],
                'interrupted_step_ids': report['member_step_ids'][len(closed):len(closed)+len(active)]}

    @staticmethod
    def describe(progress, report):
        requests = report.get('requests', [])
        steps = {}
        for index, request in enumerate(requests, 1):
            intent = request.get('intent', {})
            identity = request['step_id']
            trace = (str(intent.get('producer_step_id')) + '/condition-release'
                     if request['kind'] == 'magnetic_release' else identity)
            steps[trace] = {'step_id': identity, 'ordinal': index, 'kind': request['kind']}
            if request['kind'] == 'labware_move':
                steps[trace]['detail'] = f"{intent.get('labware', '')}: {intent.get('source', '')} → {intent.get('destination', '')}"
        active = progress.get('current_steps', [])
        last = progress.get('last_completed_step')
        if any(step not in steps for step in active) or last is not None and last not in steps:
            raise ValueError('HAM_PROGRESS_STEP_MISMATCH')
        return {**progress, 'current_steps': [steps[s] for s in active],
                'last_completed_step': steps.get(last), 'step_count': len(requests)}
