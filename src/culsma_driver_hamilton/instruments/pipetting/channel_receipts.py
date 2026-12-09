"""Project identity-bound channel observations without inventing delivered volumes."""
import json


class HamiltonChannelReceipts:
    def member_outcomes(self, prepared, outcome, evidence):
        artifacts = {a.name:a for a in prepared.artifacts}
        manifests = [a for name,a in artifacts.items() if name.endswith('hamilton-method-manifest.json')]
        manifest = manifests[0] if len(manifests)==1 else None
        if manifest is None:
            return {member.step_id:outcome for member in prepared.intent.members}
        mapping = json.loads(manifest.content)['source_mapping']
        steps = list(dict.fromkeys(row['step_id'] for row in mapping))
        native = evidence.get('physical_receipt') or evidence.get('simulation_receipt') or evidence
        observations = native.get('pipetting', {}) if isinstance(native,dict) else {}
        if evidence.get('source') == 'local_model':
            returned = {(event.get('line'),event.get('channel'),event.get('kind'))
                        for event in evidence.get('action_results',[]) if event.get('status')=='returned'}
            confirmed = {(row['step_id'],row['stroke_id'],row['native_action']) for row in mapping
                         if (row['hsl_line'],row.get('channel_index',1),row['native_action']) in returned}
        elif observations.get('status') not in ('invalid','not_monitored',None):
            confirmed = {(row['step_id'],row['stroke_id'],row['action'])
                         for row in observations.get('actions',[]) if row.get('main_error')==0}
        else:
            # Legacy unmonitored completion is still a batch fact. Never turn an
            # interrupted unmonitored method into per-channel success.
            return {step: outcome for step in steps}
        return {step: ('completed' if all((row['step_id'],row['stroke_id'],row['native_action']) in confirmed
                    for row in mapping if row['step_id']==step) else 'unknown') for step in steps}
