"""Resolve channel assignments, travel and action grouping before selecting a renderer."""
from collections.abc import Mapping
from dataclasses import replace
from .action_modules import PipettingActionModules
from .compiler import validate_profile
from .planning import advance_context
from .tips.lifecycle import TipLifecycle
from .traverse_models import PipetteTraverse
from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonActionLowering:
    def __init__(self, fragments, *, action_modules=None):
        self.fragments = fragments
        self.action_modules = action_modules if action_modules is not None else PipettingActionModules.standard()

    def validate_traverses(self, plans, profile, traverses):
        if traverses is None:
            return {}
        if not isinstance(traverses, Mapping) or set(traverses) - {plan.step_id for plan in plans}:
            raise MethodPreparationError('HAM_TRAVERSE_INVALID', 'Unknown step in traverse configuration')
        effective = {}
        for step_id, value in traverses.items():
            if not isinstance(value, PipetteTraverse):
                raise MethodPreparationError('HAM_TRAVERSE_INVALID', 'Expected a pipette traverse')
            PipetteTraverse.from_json(vars(value))
            floor = profile.pipette_traverse
            effective[step_id] = value if floor is None else PipetteTraverse(
                max(value.begin_min_tip_z_mm, floor.begin_min_tip_z_mm),
                max(value.end_min_tip_z_mm, floor.end_min_tip_z_mm),
            )
        return effective

    def lower(self, plans, profile, final_context, traverses):
        if not plans:
            raise MethodPreparationError(
                "HAM_TRANSFER_INPUT_INVALID", "No plans to emit"
            )
        TipLifecycle().validate_plan(plans, profile)
        current = plans[0].payload.planning_context
        validate_profile(current, profile)
        traverses = self.validate_traverses(plans, profile, traverses)
        for plan in plans:
            if plan.payload.tip_policy not in ("fresh_per_stroke", "same_well_mix", "dispense_then_mix"):
                raise MethodPreparationError(
                    "HAM_TIP_POLICY_UNSUPPORTED",
                    "Unknown Hamilton tip policy",
                )
            current = advance_context(current, plan)
        if current != final_context:
            raise MethodPreparationError(
                "HAM_PLANNING_STATE_INVALID",
                "Final resource state differs from plan sequence",
            )
        fragments = []
        offset = 0
        retained_traverses = {}
        assignments = {m['step_id']: m['channel'] for batch in profile.channel_batches for m in batch}
        for plan in plans:
            channel = assignments.get(plan.step_id, profile.channel_index)
            heights = traverses.get(plan.step_id, profile.pipette_traverse)
            retained = retained_traverses.get(channel)
            if not plan.payload.strokes[0].pickup and retained:
                heights = (PipetteTraverse(max(heights.begin_min_tip_z_mm, retained.end_min_tip_z_mm),
                                           max(heights.end_min_tip_z_mm, retained.end_min_tip_z_mm)) if heights else retained)
            effective_profile = replace(profile, channel_index=channel, pipette_traverse=heights)
            retained_traverses[channel] = None if plan.payload.strokes[-1].eject else heights
            fragment = self.fragments.execute(plan, effective_profile, offset)
            if profile.channel_batches:
                from culsma_driver_hamilton.instruments.pipetting.multichannel import HamiltonMultichannel
                fragment = HamiltonMultichannel().assign_action_channels(fragment, profile)
                fragment = HamiltonMultichannel().assign_shared_source_access_point(fragment, profile)
            fragments.append(fragment)
            offset += len(plan.payload.strokes)
        fragments, profile = self.action_modules.lower(tuple(fragments), profile)
        return fragments, profile
