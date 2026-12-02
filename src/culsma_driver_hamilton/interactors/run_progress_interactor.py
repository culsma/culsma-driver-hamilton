"""Resolve reported method markers to the frozen operation requests."""


class HamiltonRunProgressInteractor:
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
