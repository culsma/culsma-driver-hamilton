"""Generate VENUS geometry from Culsma data; no installed template is consulted.

Native field names and numeric flags belong here, rather than in the profiles.
The resulting files are disposable execution artifacts, not configuration inputs.
"""
from math import isfinite

from ..interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from ..layout_models import HamiltonNativeSection


def scalar(value):
    if isinstance(value, str):
        return value
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError('Finite numeric geometry required')
    return format(value, '.12g')


def polynomial(coefficients):
    """Segment-local volume polynomial; coefficients are in µL and mm."""
    if len(coefficients) != 3:
        raise ValueError('Three volume coefficients required')
    a, b, c = map(scalar, coefficients)
    return f'h*{a}' if b == c == '0' else f'h*({a}+h*({b}+h*({c})))'


def common_fields(record):
    dimensions = record['dimensions_mm']
    if len(dimensions) != 3 or any(type(x) not in (int, float) or x < 0 for x in dimensions):
        raise ValueError('Three nonnegative dimensions required')
    fields = {f'Dim.D{axis}': scalar(n) for axis, n in zip('xyz', dimensions)}
    fields.update(ReadOnly='1', Visible='1', Description='Culsma generated geometry',
                  ViewName=record['id'], UseBndry='0')
    if 'clearance_mm' in record:
        fields['Clearance'] = scalar(record['clearance_mm'])
    properties = record.get('interface_properties', {})
    fields['PropertyCnt'] = str(len(properties))
    for index, (key, value) in enumerate(sorted(properties.items()), 1):
        fields[f'Property.{index}'] = key
        fields[f'PropertyValue.{index}'] = scalar(value)
    return fields


def container_fields(record):
    fields = common_fields(record)
    geometry = record['container']
    for key, native in {'depth_mm': 'Depth', 'floor_mm': 'MaxDepth', 'base_mm': 'BaseMM',
                        'search_start_mm': 'LSHt', 'detect_liquid': 'LS',
                        'detection_sensitivity': 'cLLD'}.items():
        if key in geometry:
            fields[native] = scalar(geometry[key])
    fields.update(Shape='0', TchBase='0', TchOff='0', Segments=str(len(geometry['segments'])))
    for n, segment in enumerate(geometry['segments'], 1):
        fields[f'{n}.Shape'] = scalar(segment['shape'])
        for key, value in zip(('DX', 'DY', 'DZ'), segment['dimensions_mm']):
            fields[f'{n}.{key}'] = scalar(value)
        fields[f'{n}.Min'], fields[f'{n}.Max'] = map(scalar, segment['extent_mm'])
        fields[f'{n}.EqnOfVol'] = polynomial(segment['volume_coefficients'])
    return fields


def rack_fields(record, resolve):
    fields = common_fields(record)
    rack = record['rack']
    fields.update(Shape='1', Options='0', GrpCnt='0', UseBndry='1', SingleCntr='1',
                  StackHt=scalar(rack['stack_height_mm']), Stagger=scalar(rack['stagger']))
    fields['BndryX'], fields['BndryY'] = map(scalar, rack['boundary_mm'])
    for key, value in zip(('First', 'Inc', 'Index', 'Start'), rack['indexing']):
        fields['IX.' + key] = scalar(value)
    fields['ConnectedCtr'] = scalar(rack['connected_containers'])
    fields['DataType'] = scalar(rack['data_type'])
    fields['Hole.Shape'] = scalar(rack['hole_shape'])
    for key, value in zip('XYZ', rack['hole_dimensions_mm']):
        fields['Hole.' + key] = scalar(value)
    if 'grid' in rack:
        grid = rack['grid']
        fields['Rows'], fields['Columns'] = map(scalar, grid['size'])
        fields['Dx'], fields['Dy'] = map(scalar, grid['pitch_mm'])
    if 'positions' in rack:
        fields['HoleCnt'] = str(len(rack['positions']))
        for index, point in enumerate(rack['positions'], 1):
            for key, value in zip(('ID', 'X', 'Y'), point):
                fields[f'{index}.{key}'] = scalar(value)
    if len(rack['containers']) != 1:
        fields['SingleCntr'] = '0'
        fields['CntrCnt'] = str(len(rack['containers']))
    for index, item in enumerate(rack['containers'], 1):
        prefix = f'Cntr.{index}.'
        fields[prefix + 'file'] = resolve(item['model'])
        fields[prefix + 'base'] = scalar(item['base_mm'])
        fields[prefix + 'offsetx'], fields[prefix + 'offsety'] = map(scalar, item['offset_mm'])
    for axis, segments in rack.get('outline_mm', {}).items():
        fields['SegmentCount_' + axis] = str(len(segments))
        for index, segment in enumerate(segments):
            for key, value in zip(('LowerWidth', 'SegmentHeight', 'UpperWidth'), segment):
                fields[f'Seg_{axis}.{index}.{key}'] = scalar(value)
    return fields


def carrier_fields(record, resolve):
    fields = common_fields(record)
    fields['Site.Cnt'] = str(len(record['sites']))
    for index, site in enumerate(record['sites'], 1):
        prefix = f'Site.{index}.'
        fields.update({prefix + key: value for key, value in
                       dict(Id=site['id'], IsCovered='0', Label='1', Posn=str(index),
                            SnapBase=scalar(site['snap_base']), Stack='0', StackSize='1', Visible='1').items()})
        for key, value in zip(('X', 'Y', 'Z'), site['origin_mm']):
            fields[prefix + key] = scalar(value)
        for key, value in zip(('Dx', 'Dy'), site['dimensions_mm']):
            fields[prefix + key] = scalar(value)
        if site.get('default_model'):
            fields[prefix + 'LabwareFile'] = resolve(site['default_model'])
    return fields


def cover_fields(record):
    fields = common_fields(record)
    for key, native in {'thickness_mm': 'CoverThickness', 'covered_stack_mm': 'CoveredStackHt',
                        'base_mm': 'RackBaseToCoverBase', 'stack_mm': 'StackHt',
                        'x_extent_mm': 'XExtent', 'y_extent_mm': 'YExtent'}.items():
        if key in record['cover']:
            fields[native] = scalar(record['cover'][key])
    return fields


def encode(record, resolve):
    kind = record['kind']
    if kind == 'container':
        section, fields = 'CONTAINER', container_fields(record)
    elif kind == 'rack':
        section, fields = 'RECTRACK', rack_fields(record, resolve)
    elif kind == 'carrier':
        section, fields = 'TEMPLATE', carrier_fields(record, resolve)
    elif kind == 'cover':
        section, fields = 'COVER', cover_fields(record)
    else:
        raise ValueError(f'Unsupported geometry kind: {kind}')
    codec = HamiltonNativeArchiveInteractor()
    return codec.wrap(bytes.fromhex('0200010001000000') + codec.write_section(
        HamiltonNativeSection(section + ',default', 1 if kind in ('carrier', 'cover') else 3,
                              tuple(sorted(fields.items())))))
