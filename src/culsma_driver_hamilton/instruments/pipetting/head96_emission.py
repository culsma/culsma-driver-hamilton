"""Emit a single SDK stroke for the physical positions selected by the planner."""
from .tips.models import TipDisposal
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_number, hsl_string

FUNCTIONS = {'tip_pickup':'Head96PickUp', 'aspirate':'Head96Aspirate',
             'dispense':'Head96Dispense', 'tip_eject':'Head96Eject'}


def head96_call(phase, profile, index):
    from culsma_driver_hamilton.instruments.pipetting.head_selection import HamiltonHeadSelection
    if profile.tip_disposal is TipDisposal.RETURN_TO_ORIGIN:
        from culsma_driver_hamilton.models import MethodPreparationError
        raise MethodPreparationError('HAM_TIP_POLICY_UNSUPPORTED', 'Head96Eject has no origin sequence')
    selected = HamiltonHeadSelection().profile_for_tips(tuple(f for f, _ in phase.members), profile)
    action = phase.members[0][1]
    kind = action.native_action
    lanes = {a.channel_index for _,a in phase.members}
    mask = ''.join('1' if lane in lanes else '0' for lane in range(1,97))
    function = FUNCTIONS[kind]
    seq = f'channelPositions{index}'
    args = ['ML_STAR']
    if kind != 'tip_eject':
        args.append(seq)
    args.append(hsl_string(mask))
    if kind == 'tip_pickup' and len(lanes) != 96 and not phase.full_pickup_positions:
        from culsma_driver_hamilton.instruments.pipetting.head_selection import pickup_strip
        function = 'Head96PickUpRows' if pickup_strip([i-1 for i in lanes]) == 'rows' else 'Head96PickUpPartial'
    if kind in ('aspirate','dispense'):
        params = {p.name:p.value for p in action.arguments}
        args.append(hsl_number(action.stroke.volume_uL))
        args.extend(hsl_number(params[key]) for key in
                    ('liquidHeight','liquidFollowing','submergeDepth','capacitiveLLD',
                     'airTransportRetractDist','mixCycles','mixPosition','mixVolume'))
        if kind == 'aspirate':
            args.extend((hsl_string(selected.head96.liquid_classes.get(params['liquidClass'], selected.head96.liquid_class)), hsl_number(params['aspirateMode'])))
        else:
            args.extend(hsl_number(params[key]) for key in ('dispenseMode','sideTouch'))
    return function, f'stepResults = CulsmaPipetting::{function}(' + ', '.join(args) + ');'
