"""Project independent geometry records into the aspiration calculator."""
from culsma_driver_hamilton.instruments.pipetting.aspiration.geometry import number


def vessel_geometry(record, positions):
    container = record['container']
    wall, volumes = [], []
    for segment in sorted(container['segments'], key=lambda item: item['extent_mm'][0]):
        start, end = map(number, segment['extent_mm'])
        x, y, z = map(number, segment['dimensions_mm'])
        shape = segment['shape']
        if shape == 3:
            lower, upper = y / 2, x / 2
        elif shape == 1:
            lower = upper = min(x, y) / 2
        elif shape == 0:
            lower = upper = z / 2
        else:
            raise ValueError('Unsupported well cross-section')
        if start != (volumes[-1][0] if volumes else 0) or end <= start:
            raise ValueError('Container segments must be contiguous')
        if wall and wall[-1] != [start, lower]:
            raise ValueError('Container outline must be continuous')
        if not wall:
            wall.append([start, lower])
        wall.append([end, upper])
        volumes.append([end, *map(number, segment['volume_coefficients'])])
    if not volumes or volumes[-1][0] != number(container['depth_mm']):
        raise ValueError('Container depth differs from its segments')
    return dict(positions=list(positions), native_floor_mm=container['floor_mm'],
                volume_segments=[list(map(str, row)) for row in volumes],
                inner_radius_mm=[list(map(str, row)) for row in wall])


def nozzle_geometry(record):
    segments = [item for item in record['container']['segments'] if item['extent_mm'][0] == 0]
    if len(segments) != 1 or segments[0]['shape'] != 3:
        raise ValueError('A single distal tip taper is required')
    tip = segments[0]
    return dict(outer_radius_mm=[['0', str(number(tip['dimensions_mm'][1]) / 2)],
                                [str(tip['extent_mm'][1]), str(number(tip['dimensions_mm'][0]) / 2)]],
                inlet_top_mm=0)


def container_record(catalogue, rack_path):
    rack = catalogue.record(rack_path)
    containers = rack['rack']['containers']
    if len(containers) != 1:
        raise ValueError('A uniform container model is required for aspiration')
    return catalogue.record(catalogue.path(containers[0]['model']))
