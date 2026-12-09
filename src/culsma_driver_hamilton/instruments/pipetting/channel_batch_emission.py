"""Insert channel phases into existing protocol blocks without splitting a run."""
from dataclasses import replace
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
from culsma_driver_hamilton.instruments.pipetting.multichannel_emission import HamiltonMultichannelEmission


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
        declarations, bodies, skipped, all_phases = [], {}, set(), []
        emitter=HamiltonMultichannelEmission()
        from culsma_driver_hamilton.instruments.pipetting.head_selection import HamiltonHeadSelection
        choices = HamiltonHeadSelection().choose(fragments, profile)
        for choice in choices:
            batches = choice.batches
            members=list(dict.fromkeys(member['step_id'] for batch in batches for member in batch))
            phases = choice.phases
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
        return declarations,bodies,skipped,emitter.monitoring_contract(fragments,profile,all_phases,choices)
