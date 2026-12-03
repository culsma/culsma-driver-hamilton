"""Insert channel phases into existing protocol blocks without splitting a run."""
from dataclasses import replace
from ...interactors.hsl_actions_interactor import hsl_string
from .multichannel import HamiltonMultichannel
from .multichannel_emission import HamiltonMultichannelEmission


class HamiltonChannelBatchEmission:
    @staticmethod
    def statement_groups(batches):
        """Keep every aliquot of a statement inside its original step boundary."""
        groups=[]
        for batch in batches:
            identities={m['step_id'] for m in batch}
            if groups and identities & {m['step_id'] for b in groups[-1] for m in b}:
                groups[-1].append(batch)
            else:
                groups.append([batch])
        return tuple(tuple(group) for group in groups)

    def render_transfer_groups(self, fragments, profile, entries, serializer, *, cleanup=False, placements=None):
        if placements is not None:
            profile = replace(profile, position_coordinates=HamiltonMultichannel().coordinates(placements))
        by_step={f.plan.step_id:f for f in fragments}
        declarations, bodies, skipped, all_phases = [], {}, set(), []
        emitter=HamiltonMultichannelEmission()
        for batches in self.statement_groups(profile.channel_batches):
            members=list(dict.fromkeys(member['step_id'] for batch in batches for member in batch))
            selected=tuple(by_step[identity] for identity in members)
            phases=HamiltonMultichannel().build_phase_batches(selected,replace(profile,channel_batches=batches))
            header,body,_=emitter.render_phases(phases,profile,entries,serializer,
                first_phase=len(all_phases),cleanup=cleanup,batch=True)
            declarations+=header
            all_phases.extend(phases)
            # The outer existing step block owns the first member. All remaining
            # members explicitly start before native work and return after it.
            if len(members)>1:
                group=' '.join(members)
                body=[f'Trace({hsl_string("[CULSMA_CHANNEL_GROUP] BEGIN "+group)});',
                      *[f'Trace({hsl_string("[CULSMA_BATCH] STEP_BEGIN "+s)});' for s in members[1:]],
                      *body,
                      *[f'Trace({hsl_string("[CULSMA_BATCH] STEP_RETURNED "+s)});' for s in members[1:]],
                      f'Trace({hsl_string("[CULSMA_CHANNEL_GROUP] END "+group)});']
            bodies[members[0]]=body
            skipped.update(members[1:])
        return declarations,bodies,skipped,emitter.monitoring_contract(fragments,profile,all_phases)
