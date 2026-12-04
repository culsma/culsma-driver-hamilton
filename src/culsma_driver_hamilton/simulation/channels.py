"""Decode native channel vectors and maintain independent channel state."""
from dataclasses import replace
from decimal import Decimal
from .models import SimulationError


def native_channel_coordinates(content):
    """Read geometry from the emitted layout and owned labware data, not action plans."""
    from math import cos,sin,radians
    from ..interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
    from ..labware_profiles.catalogue import LabwareProfiles
    codec=HamiltonNativeArchiveInteractor()
    section,_=codec.read_section(content,len(codec.header))
    fields=dict(section.fields)
    profiles=LabwareProfiles()
    result=[]
    for index in range(1,int(fields['Labware.Cnt'])+1):
        prefix=f'Labware.{index}.'
        try:record=profiles.record(fields[prefix+'File'])
        except KeyError:continue
        rack=record.get('rack',{})
        points=rack.get('positions',())
        if 'grid' in rack:
            rows,columns=rack['grid']['size'];dx,dy=rack['grid']['pitch_mm']
            labeled=rack['indexing'][2]==1
            points=[(f'{chr(65+row)}{col+1}' if labeled else str(col*rows+row+1),col*dx,-row*dy)
                    for col in range(columns) for row in range(rows)]
        x,y=float(fields[prefix+'TForm.3.X']),float(fields[prefix+'TForm.3.Y'])
        angle=radians(float(fields[prefix+'Angle']))
        for name,px,py in points:
            result.append((fields[prefix+'Id']+'/'+str(name),x+px*cos(angle)-py*sin(angle),y+px*sin(angle)+py*cos(angle)))
    return tuple(result)


def validate_channel_geometry(channels, locations, coordinates):
    if len(channels)<2:return
    points={row[0]:row[1:] for row in coordinates}
    if any(location not in points for location in locations):
        raise SimulationError('HAM_LOCAL_CHANNEL_GEOMETRY_UNKNOWN')
    positions=[(channel,*points[location]) for channel,location in zip(channels,locations)]
    if (max(p[1] for p in positions)-min(p[1] for p in positions)>0.01
            or any(a[2]-b[2]<(b[0]-a[0])*9-0.01 for a,b in zip(positions,positions[1:]))):
        raise SimulationError('HAM_LOCAL_CHANNEL_GEOMETRY_INVALID')


def decode_channel_vector(decoder, function, values, signatures, sequences, arrays, positions, profile, line):
    args=dict(zip(signatures[function],values))
    typed,mask=args['channelVariable']
    if typed!='string' or len(mask)!=8 or set(mask)-{'0','1'} or '1' not in mask:
        raise SimulationError('HAM_LOCAL_CHANNEL_PATTERN_INVALID')
    channels=[i+1 for i,c in enumerate(mask) if c=='1']
    allowed=getattr(profile,'available_channels',()) or (profile.channel_index,)
    if not set(channels)<=set(allowed):
        raise SimulationError('HAM_LOCAL_CHANNEL_UNAVAILABLE')
    kind=decoder.functions[function]
    sequence_name={'tip_pickup':'tipSequence','aspirate':'aspirateSequence','dispense':'dispenseSequence','tip_eject':'wasteSequence'}[kind]
    symbol=args[sequence_name][1]
    locations,ready=sequences.get(symbol,(None,False))
    locations=locations if isinstance(locations,(tuple,list)) else [locations]
    if not ready or len(locations)!=len(channels) or len(set(locations))!=len(locations):
        raise SimulationError('HAM_LOCAL_CHANNEL_SEQUENCE_INVALID')
    validate_channel_geometry(channels,locations,profile.channel_coordinates)
    volume_symbol=args.get('volumeArray',('',None))[1]
    vector=arrays.get(volume_symbol,[])
    if kind in ('aspirate','dispense') and (len(vector)!=16 or any(v for i,v in enumerate(vector,1) if i not in channels)):
        raise SimulationError('HAM_LOCAL_VOLUME_ARRAY_INVALID')
    actions=[]
    for channel,location in zip(channels,locations):
        per_args={**args,'channelVariable':('string','0'*(channel-1)+'1'+'0'*(8-channel))}
        per_sequences={**sequences,symbol:(location,True)}
        per_arrays={**arrays}
        if vector:
            per_arrays[volume_symbol]=[v if i==channel else Decimal(0) for i,v in enumerate(vector,1)]
        action=decoder.action(function,[per_args[k] for k in signatures[function]],signatures,
                              per_sequences,per_arrays,positions,replace(profile,channel_index=channel),line)
        actions.append(replace(action,channel_index=channel))
    return replace(actions[0],channel_actions=tuple(actions))


def apply_channel_action(interactor, action, state, profile):
    channel=str(action.channel_index)
    if not state.channels and (state.tip_attached or Decimal(state.channel_volume_uL)):
        state.channels[str(profile.channel_index)] = {'tip_attached':state.tip_attached,'volume_uL':state.channel_volume_uL}
    current=state.channels.setdefault(channel,{'tip_attached':False,'volume_uL':'0'})
    # The scalar transition remains the single volume/geometry rule implementation.
    state.tip_attached=current['tip_attached']
    state.channel_volume_uL=current['volume_uL']
    state.tip_identity=current.get('tip_identity')
    try:
        event=interactor.apply_scalar(action,state,replace(profile,channel_index=action.channel_index))
        if 'tip_z_mm' in current:
            if action.kind == 'tip_eject':
                current.pop('tip_z_mm', None)
                current.pop('location', None)
            elif action.kind in ('tip_pickup', 'aspirate', 'dispense'):
                # Native SDK steps end at their default transit height. This is
                # model state, not an observed encoder position.
                current.update(tip_z_mm='245', location=action.location)
        return {**event,'channel':action.channel_index,'native_action_line':action.line}
    finally:
        current.update(tip_attached=state.tip_attached,volume_uL=state.channel_volume_uL,tip_identity=state.tip_identity)
        state.tip_identity=None
        state.tip_attached=any(c['tip_attached'] for c in state.channels.values())
        state.channel_volume_uL=str(sum((Decimal(c['volume_uL']) for c in state.channels.values()),Decimal(0)))


def validate_channel_group_markers(lines):
    """Collapse only verified bookkeeping traces; every native statement stays."""
    import re
    result, members, begins, returns = [], None, [], []
    for number,line in lines:
        marker=re.fullmatch(r'Trace\("\[CULSMA_CHANNEL_GROUP\] (BEGIN|END) ([^"\\]+)"\);',line)
        if marker:
            kind,group=marker.groups()
            ids=group.split(' ')
            if kind=='BEGIN':
                if members is not None or len(ids)<2 or len(set(ids))!=len(ids) or not result or result[-1][1]!=f'Trace("[CULSMA_BATCH] STEP_BEGIN {ids[0]}");':
                    raise SimulationError('HAM_LOCAL_CHANNEL_GROUP_INVALID')
                members,begins,returns=ids,[],[]
            else:
                if ids!=members or begins!=members[1:] or returns!=members[1:]:
                    raise SimulationError('HAM_LOCAL_CHANNEL_GROUP_INVALID')
                members=None
            continue
        step=re.fullmatch(r'Trace\("\[CULSMA_BATCH\] STEP_(BEGIN|RETURNED) ([^"\\]+)"\);',line)
        if members is not None and step:
            kind,identity=step.groups()
            if kind=='BEGIN':
                if returns:raise SimulationError('HAM_LOCAL_CHANNEL_GROUP_INVALID')
                begins.append(identity)
            else:
                if begins!=members[1:]:raise SimulationError('HAM_LOCAL_CHANNEL_GROUP_INVALID')
                returns.append(identity)
            continue
        if members is not None and (begins!=members[1:] or returns):
            raise SimulationError('HAM_LOCAL_CHANNEL_GROUP_INVALID')
        result.append((number,line))
    if members is not None:
        raise SimulationError('HAM_LOCAL_CHANNEL_GROUP_INVALID')
    return result
