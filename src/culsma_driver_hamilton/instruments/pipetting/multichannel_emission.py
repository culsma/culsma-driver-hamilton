"""One phase serializer shared by standalone and whole-protocol methods."""
from dataclasses import replace
from hashlib import sha256
import json
from culsma_driver_hamilton.instruments.pipetting.compilation_models import HamiltonActionSourceMapping
from culsma_driver_hamilton.models import MethodArtifact
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string, hsl_number
from culsma_driver_hamilton.instruments.pipetting.emission import make_hsl_artifact
from culsma_driver_hamilton.instruments.pipetting.catalog import method_libraries
from culsma_driver_hamilton.instruments.pipetting.monitoring import HamiltonPipettingMonitoringEmitter
from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel


class HamiltonMultichannelEmission:
    def render_phases(self, phases, profile, entries, serializer, *, first_phase=0, cleanup=False, batch=False):
        planner, monitoring = HamiltonMultichannel(), HamiltonPipettingMonitoringEmitter()
        declarations, body, mapping = [], [], []
        from culsma_driver_hamilton.instruments.pipetting.traverse_models import PipetteTraverse
        heights = [f.pipette_traverse for phase in phases for f, _ in phase.members if f.pipette_traverse]
        # All phases share the arm and obstacles, including scalar access phases.
        travel = (PipetteTraverse(max(h.begin_min_tip_z_mm for h in heights),
                                 max(h.end_min_tip_z_mm for h in heights)) if heights else None)
        for index, phase in enumerate(phases,first_phase):
            if not (phase.head96 and phase.members[0][1].native_action == 'tip_eject'):
                declarations.append(f'sequence channelPositions{index};')
                positions = phase.full_pickup_positions or tuple(planner.action_position(f,a) for f,a in phase.members)
                for position in positions:
                    body.append(f'channelPositions{index}.Add({hsl_string(position.labware_id)}, {hsl_string(position.position)});')
                body.append(f'channelPositions{index}.SetCurrentPosition(1);')
            if phase.head96:
                from culsma_driver_hamilton.instruments.pipetting.head96_emission import head96_call
                function, call = head96_call(phase, profile, index)
                body.append(call)
                entry = entries[function]
                for fragment, action in phase.members:
                    stroke = action.stroke
                    mapping.append(HamiltonActionSourceMapping(fragment.plan.step_id, fragment.plan.span,
                        stroke.aliquot_index, stroke.action_id, action.native_action, len(body), function,
                        'pipetting_sdk/'+entry['name'], entry['record_guid'], stroke.volume_uL,
                        stroke.tip_index, action.channel_index, phase.purpose))
                if batch:
                    body.append(f'Trace("[CULSMA_BATCH] CALL_RETURNED channel_phase_{index}");')
                else:
                    body += ['for (resultIndex=0; resultIndex<stepResults.GetSize(); resultIndex++) {',
                        'Trace('+hsl_string('[CULSMA] CALL_RETURNED batch_'+str(index)+' '+phase.members[0][1].native_action)+', " index=", resultIndex, " value=", stepResults.GetAt(resultIndex));','}']
                continue
            declarations.append(f'variable channelVolumes{index}[];')
            volumes={a.channel_index:a.native_volume_uL for _,a in phase.members}
            body += [f'channelVolumes{index}.AddAsLast({hsl_number(volumes.get(c,0))});' for c in range(1,17)]
            merged=planner.merged_arguments(phase,index)
            if profile.monitoring.enabled:
                body.append('monitoringPhaseError=0;')
            mask = next(a.value for a in merged.arguments if a.name == 'channelVariable')
            if travel:
                body += travel.approach_sequence(merged.native_action, f'channelPositions{index}', mask)
            for fragment,action in phase.members:
                body += monitoring.before(action,replace(profile,channel_index=action.channel_index))
            entry=entries[merged.function_name]
            body.append(serializer.execute(merged,tuple(entry['parameters'])))
            line=len(body)
            for fragment,action in phase.members:
                stroke=action.stroke
                mapping.append(HamiltonActionSourceMapping(fragment.plan.step_id,fragment.plan.span,
                    stroke.aliquot_index,stroke.action_id,action.native_action,line,action.function_name,
                    'pipetting_sdk/'+entry['name'],entry['record_guid'],stroke.volume_uL,stroke.tip_index,action.channel_index,phase.purpose))
                body += monitoring.after(action,replace(profile,channel_index=action.channel_index),cleanup=cleanup,defer_failure=True)
            if profile.monitoring.enabled:
                failure='Cleanup(); abort;' if cleanup else 'abort;'
                body.append('if(monitoringPhaseError!=0) { Trace("[CULSMA] BODY_ERROR pipetting_monitoring_failed"); '+failure+' }')
            if batch:
                body.append(f'Trace("[CULSMA_BATCH] CALL_RETURNED channel_phase_{index}");')
            else:
                body += ['for (resultIndex=0; resultIndex<stepResults.GetSize(); resultIndex++) {',
                    'Trace('+hsl_string('[CULSMA] CALL_RETURNED batch_'+str(index)+' '+merged.native_action)+', " index=", resultIndex, " value=", stepResults.GetAt(resultIndex));','}']
            if travel:
                body += travel.depart(merged.native_action, mask)
        return declarations,body,mapping

    def monitoring_contract(self, fragments, profile, phases, choices=()):
        monitoring=HamiltonPipettingMonitoringEmitter()
        contract=json.loads(monitoring.contract(fragments,profile).content)
        contract['actions'] = []
        for index, phase in enumerate(phases):
            for fragment, action in phase.members:
                row = json.loads(monitoring.contract((replace(fragment, actions=(action,)),), profile).content)['actions'][0]
                row.update(phase=index)
                row.setdefault('purpose', phase.purpose)
                if phase.head96 and action.native_action == 'tip_eject':
                    row.update(labware='Head96', position='default_waste')
                contract['actions'].append(row)
        if choices:
            contract['head_selection'] = json.loads(self.selection_report(choices).content)
        raw=json.dumps(contract,sort_keys=True).encode()
        return MethodArtifact('pipetting-monitoring.json','application/json',raw,sha256(raw).hexdigest())

    def emit(self,result,serializer):
        from culsma_driver_hamilton.instruments.pipetting.head_selection import HamiltonHeadSelection
        # This serializer applies one traversal envelope to the whole move block.
        # Only the independent channels currently implement its raised transit.
        selection_profile = result.profile
        if selection_profile.head96 and any(f.pipette_traverse for f in result.fragments):
            selection_profile = replace(selection_profile, head96=None)
        choices = HamiltonHeadSelection().choose(result.fragments, selection_profile)
        phases = [phase for choice in choices for phase in choice.phases]
        artifacts={a.name:a for a in result.artifacts}
        source=artifacts[result.entrypoint].content.decode('ascii').splitlines()
        start=source.index('namespace _Method { method main() void {')
        initialize=next(i for i,s in enumerate(source) if s=='stepResults = CulsmaPipetting::Prep_Initialize_002(ML_STAR, 0);')
        end=next(i for i,s in enumerate(source) if s.startswith('Trace("[CULSMA] BODY_RETURNED'))
        _,_,entries=method_libraries(result.artifacts)
        declarations,body,mapping=self.render_phases(phases,result.profile,entries,serializer)
        # Original scalar declarations are unused; only retain the common preamble.
        prefix=[s for s in source[:start] if not s.startswith(('sequence ','variable volumes'))]
        prefix += declarations+source[start:initialize+1]
        mapping=[replace(row,hsl_line=row.hsl_line+len(prefix)) for row in mapping]
        lines=[s for s in prefix+body+source[end:] if not s.startswith('// $$author=')]
        artifacts[result.entrypoint]=make_hsl_artifact(result.entrypoint,lines)
        artifacts['pipetting-monitoring.json']=self.monitoring_contract(result.fragments,result.profile,phases,choices)
        order={(f.plan.step_id,a.stroke.action_id,a.native_action):i for i,(f,a) in
               enumerate((f,a) for f in result.fragments for a in f.actions)}
        preparations = {f.actions[0].stroke.action_id: f for phase in phases if phase.purpose == 'tip_staging' for f,_ in phase.members}
        preparation_order = {(f.plan.step_id,a.stroke.action_id,a.native_action):i for i,(f,a) in
                             enumerate((f,a) for f in preparations.values() for a in f.actions)}
        mapping.sort(key=lambda m: (m.purpose != 'transfer',
            (order if m.purpose == 'transfer' else preparation_order)[m.step_id,m.stroke_id,m.native_action]))
        artifacts['head-selection.json'] = self.selection_report(choices)
        return replace(result,artifacts=tuple(artifacts.values()),source_mapping=tuple(mapping),
                       preparation_fragments=tuple(preparations.values()))

    def selection_report(self, choices):
        rows = []
        for choice in choices:
            stages = [p for p in choice.phases if p.purpose == 'tip_staging']
            rows.append({'steps': list(dict.fromkeys(m['step_id'] for b in choice.batches for m in b)),
                         'heads': ['head96' if p.head96 else 'channels' for p in choice.phases],
                         'staging_calls': len(stages), 'native_calls': len(choice.phases),
                         'head_switches': choice.head_switches,
                         'phases': [{'head': 'head96' if p.head96 else 'channels', 'purpose': p.purpose,
                             'action': p.members[0][1].native_action, 'channels': len(p.members),
                             'estimated_seconds': choice.phase_estimates[i] if choice.phase_estimates else None}
                             for i,p in enumerate(choice.phases)],
                         'estimated_seconds': choice.estimated_seconds, 'timing_profile': choice.timing_profile,
                         'basis': 'configured_full_call_estimates' if choice.timing_profile else 'native_call_equivalents',
                         'tip_moves': [{'tip_index': a.stroke.tip_index,
                             'source': vars(HamiltonMultichannel().action_position(f, f.actions[0])),
                             'target': vars(HamiltonMultichannel().action_position(f, a))}
                             for p in stages for f,a in p.members if a.native_action == 'tip_eject']})
        raw = json.dumps({'schema': 'hamilton_head_selection_v1', 'status': 'planned', 'choices': rows}, sort_keys=True).encode()
        return MethodArtifact('head-selection.json', 'application/json', raw, sha256(raw).hexdigest())
