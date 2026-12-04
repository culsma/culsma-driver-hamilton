"""One phase serializer shared by standalone and whole-protocol methods."""
from dataclasses import replace
from hashlib import sha256
import json
from ...compilation_models import HamiltonActionSourceMapping
from ...models import MethodArtifact
from ...interactors.hsl_actions_interactor import hsl_string, hsl_number
from ...hsl import make_hsl_artifact
from ...operations.pipetting.catalog import method_libraries
from ...pipetting_monitoring import HamiltonPipettingMonitoringEmitter
from .multichannel import HamiltonMultichannel


class HamiltonMultichannelEmission:
    def render_phases(self, phases, profile, entries, serializer, *, first_phase=0, cleanup=False, batch=False):
        planner, monitoring = HamiltonMultichannel(), HamiltonPipettingMonitoringEmitter()
        declarations, body, mapping = [], [], []
        from ...pipette_traverse import PipetteTraverse
        heights = [f.pipette_traverse for phase in phases for f, _ in phase.members if f.pipette_traverse]
        # All phases share the arm and obstacles, including scalar access phases.
        travel = (PipetteTraverse(max(h.begin_min_tip_z_mm for h in heights),
                                 max(h.end_min_tip_z_mm for h in heights)) if heights else None)
        for index, phase in enumerate(phases,first_phase):
            if not (phase.head96 and phase.members[0][1].native_action == 'tip_eject'):
                declarations.append(f'sequence channelPositions{index};')
                for fragment, action in phase.members:
                    position=planner.action_position(fragment,action)
                    body.append(f'channelPositions{index}.Add({hsl_string(position.labware_id)}, {hsl_string(position.position)});')
                body.append(f'channelPositions{index}.SetCurrentPosition(1);')
            if phase.head96:
                from .head96_emission import head96_call
                function, call = head96_call(phase, profile, index)
                body.append(call)
                entry = entries[function]
                for fragment, action in phase.members:
                    stroke = action.stroke
                    mapping.append(HamiltonActionSourceMapping(fragment.plan.step_id, fragment.plan.span,
                        stroke.aliquot_index, stroke.action_id, action.native_action, len(body), function,
                        'pipetting_sdk/'+entry['name'], entry['record_guid'], stroke.volume_uL,
                        stroke.tip_index, action.channel_index))
                if batch:
                    body.append(f'Trace("[CULSMA_BATCH] CALL_RETURNED channel_phase_{index}");')
                else:
                    body += ['for (resultIndex=0; resultIndex<stepResults.GetSize(); resultIndex++) {',
                        'Trace('+hsl_string('[CULSMA] CALL_RETURNED batch_'+str(index)+' '+phase.members[0][1].native_action)+', " index=", resultIndex, " value=", stepResults.GetAt(resultIndex));','}']
                continue
            declarations.append(f'variable channelVolumes{index}[];')
            volumes={a.channel_index:a.stroke.volume_uL for _,a in phase.members}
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
                    'pipetting_sdk/'+entry['name'],entry['record_guid'],stroke.volume_uL,stroke.tip_index,action.channel_index))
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

    def monitoring_contract(self, fragments, profile, phases):
        monitoring=HamiltonPipettingMonitoringEmitter()
        contract=json.loads(monitoring.contract(fragments,profile).content)
        tokens={a['token']:a for a in contract['actions']}
        contract['actions']=[{**tokens[monitoring.token(action)],'channel':str(action.channel_index),'phase':index,
                              **({'labware':'Head96','position':'default_waste'} if phase.head96 and action.native_action=='tip_eject' else {})}
                             for index,phase in enumerate(phases) for _,action in phase.members]
        raw=json.dumps(contract,sort_keys=True).encode()
        return MethodArtifact('pipetting-monitoring.json','application/json',raw,sha256(raw).hexdigest())

    def emit(self,result,serializer):
        from .head_selection import HamiltonHeadSelection
        # This serializer applies one traversal envelope to the whole move block.
        # Only the independent channels currently implement its raised transit.
        selection_profile = result.profile
        if selection_profile.head96 and any(f.pipette_traverse for f in result.fragments):
            selection_profile = replace(selection_profile, head96=None)
        phases = [phase for choice in HamiltonHeadSelection().choose(result.fragments, selection_profile)
                  for phase in choice.phases]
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
        artifacts['pipetting-monitoring.json']=self.monitoring_contract(result.fragments,result.profile,phases)
        order={(f.plan.step_id,a.stroke.action_id,a.native_action):i for i,(f,a) in
               enumerate((f,a) for f in result.fragments for a in f.actions)}
        mapping.sort(key=lambda m:order[m.step_id,m.stroke_id,m.native_action])
        return replace(result,artifacts=tuple(artifacts.values()),source_mapping=tuple(mapping))
