"""Decode the native common-volume stroke into its actual participating wells."""
from dataclasses import replace
from decimal import Decimal
from .models import DecodedAction, SimulationError

HEAD96 = {'Head96PickUp':'tip_pickup', 'Head96PickUpPartial':'tip_pickup', 'Head96PickUpRows':'tip_pickup',
          'Head96Aspirate':'aspirate', 'Head96Dispense':'dispense', 'Head96Eject':'tip_eject'}


def decode_head96(function, args, sequences, positions, profile, line):
    mask = args['mask'][1]
    if (not profile.head96_liquid_classes or args['mask'][0] != 'string' or len(mask) != 96
            or set(mask)-{'0','1'} or '1' not in mask):
        raise SimulationError('HAM_LOCAL_HEAD96_UNAVAILABLE')
    lanes = [i+1 for i, bit in enumerate(mask) if bit == '1']
    kind = HEAD96[function]
    if function == 'Head96PickUp' and len(lanes) != 96:
        raise SimulationError('HAM_LOCAL_CHANNEL_PATTERN_INVALID')
    if kind == 'tip_eject':
        locations = ['Head96/default_waste'] * len(lanes)
    else:
        sequence = args.get('l_seqPositions', args.get('l_seqTips'))
        locations, ready = sequences.get(sequence[1], ((), False))
        if (sequence[0] != 'reference' or not ready or len(locations) != len(lanes)
                or len(set(locations)) != len(lanes) or not set(locations) <= positions):
            raise SimulationError('HAM_LOCAL_CHANNEL_SEQUENCE_INVALID')
        coordinates = {loc:(x,y) for loc,x,y in profile.channel_coordinates}
        if any(loc not in coordinates for loc in locations):
            raise SimulationError('HAM_LOCAL_CHANNEL_GEOMETRY_UNKNOWN')
        origins = [(coordinates[loc][0] - 9*((lane-1)//8), coordinates[loc][1] + 9*((lane-1)%8))
                   for lane,loc in zip(lanes,locations)]
        if any(abs(x - origins[0][0]) > 0.01 or abs(y - origins[0][1]) > 0.01 for x,y in origins):
            raise SimulationError('HAM_LOCAL_CHANNEL_GEOMETRY_INVALID')
    if kind == 'aspirate' and args['l_strLiquidClass'][1] not in profile.head96_liquid_classes:
        raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', 'MPH96 liquid class')
    volume = str(args.get('l_fltVolume', ('number', 0))[1])
    parameters = {name: str(args[key][1]) for name,key in (
        ('liquidHeight','l_fltFixedHeight'),('capacitiveLLD','l_intCLLD'),
        ('aspirateMode','l_intAspMode'),('submergeDepth','l_fltSubmergeDepth'),
        ('liquidFollowing','l_blnLiquidFollowing')) if key in args}
    if kind in ('aspirate','dispense'):
        # The SDK records for these strokes use fixed height and no touch-off.
        parameters.update(touchOff='0', pressureLLD='0', aspPosAboveTouch='0')
        liquid = profile.head96_liquid_classes[args['l_strLiquidClass'][1]] if kind == 'aspirate' else None
        if liquid:
            parameters['liquidClass'] = liquid
        heights = profile.aspiration_heights_mm if kind == 'aspirate' else profile.dispense_heights_mm
        selected_by_geometry = kind == 'aspirate' and any(
            r['labware'] == locations[0].rsplit('/',1)[0] and r['liquid_class'] == liquid
            for r in profile.aspiration_methods)
        if not selected_by_geometry and Decimal(parameters['liquidHeight']) not in {Decimal(h) for h in heights}:
            raise SimulationError('HAM_LOCAL_PARAMETER_UNSUPPORTED', 'MPH96 liquid height')
    actions = tuple(DecodedAction(kind,function,line,loc,volume,tuple(parameters.items()),channel_index=lane)
                    for loc,lane in zip(locations,lanes))
    return replace(actions[0], channel_actions=actions)
