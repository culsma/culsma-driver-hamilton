"""Read supported VENUS container and tip shapes in their native bottom coordinates."""
import re

from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import number


def native_container(fields, positions):
    sections = sorted((number(fields[f'{i}.Min']), i) for i in range(1, int(fields['Segments']) + 1))
    wall, segments = [], []
    for start, i in sections:
        prefix = f'{i}.'
        end = number(fields[prefix + 'Max'])
        equation = re.fullmatch(r'h\*([0-9]+(?:\.[0-9]+)?)', fields[prefix + 'EqnOfVol'])
        if not equation or start != (segments[-1][0] if segments else 0) or end <= start:
            raise ValueError('Unsupported volume curve in native container')
        x, y = (number(fields[prefix + key]) / 2 for key in ('DX', 'DY'))
        shape = fields[prefix + 'Shape']
        if shape == '3':
            lower, upper = y, x
        elif shape == '1':
            lower = upper = min(x, y)
        else:
            raise ValueError('Unsupported cross-section in native container')
        if wall and wall[-1] != [start, lower]:
            raise ValueError('Discontinuous native outline')
        if not wall:
            wall.append([start, lower])
        wall.append([end, upper])
        segments.append([end, number(equation[1]), 0, 0])
    if segments[-1][0] != number(fields['Depth']):
        raise ValueError('Native depth differs from segment extent')
    return dict(positions=list(positions), native_floor_mm=fields['MaxDepth'],
                volume_segments=[list(map(str, row)) for row in segments],
                inner_radius_mm=[list(map(str, row)) for row in wall])


def native_tip(fields):
    # Only the distal taper is used as the working length. VENUS supplies its tool offset.
    if fields['2.Shape'] != '3' or number(fields['2.Min']) != 0:
        raise ValueError('Unsupported native tip taper')
    return dict(outer_radius_mm=[['0', str(number(fields['2.DY']) / 2)],
                                 [fields['2.Max'], str(number(fields['2.DX']) / 2)]],
                inlet_top_mm=0)
