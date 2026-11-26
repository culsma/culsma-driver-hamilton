"""Build Culsma-owned VENUS-format candidates from published Corning geometry.

These are custom definitions, not Hamilton files or a physical commissioning.
No instrument is accessed and no vendor file is used as a template.
"""
from pathlib import Path
import json
import math
from culsma_driver_hamilton.interactors.native_archive_interactor import HamiltonNativeArchiveInteractor
from culsma_driver_hamilton.layout_models import HamiltonNativeSection

MODEL='Culsma_Corning_24_3400ul'
RACK=r'Culsma\Corning_24_3400ul.rck'
CONTAINER=r'Culsma\Corning_24_3400ul.ctr'
GEOMETRY={'rows':4,'columns':6,'pitch_mm':19.3,'length_mm':127.76,'width_mm':85.47,
    'height_mm':20.27,'a1_x_mm':17.46,'a1_y_mm':71.69,'bottom_z_mm':2.871,
    'depth_mm':17.399,'top_diameter_mm':16.256,'bottom_diameter_mm':15.62,'capacity_uL':3400}


def volume_at_height(height):
    """Geometric frustum volume, independent of the conservative fill capacity."""
    if type(height) not in (int,float) or not math.isfinite(height) or not 0<=height<=GEOMETRY['depth_mm']:
        raise ValueError('Height outside this well')
    radius=GEOMETRY['bottom_diameter_mm']/2
    slope=(GEOMETRY['top_diameter_mm']/2-radius)/GEOMETRY['depth_mm']
    return math.pi*(radius*radius*height+radius*slope*height**2+slope*slope*height**3/3)


def native_artifacts():
    g=GEOMETRY
    fmt=lambda value:format(value,'.12g')
    rack={'Rows':str(g['rows']),'Columns':str(g['columns']),'Dx':fmt(g['pitch_mm']),'Dy':fmt(g['pitch_mm']),
        'Dim.Dx':fmt(g['length_mm']),'Dim.Dy':fmt(g['width_mm']),'Dim.Dz':fmt(g['height_mm']),
        'BndryX':fmt(g['a1_x_mm']),'BndryY':fmt(g['width_mm']-g['a1_y_mm']),
        'Cntr.1.file':CONTAINER,'Cntr.1.base':fmt(g['bottom_z_mm']),
        'IX.First':'1','IX.Inc':'1','IX.Index':'0','IX.Start':'0','DataType':'2','ConnectedCtr':'0',
        'SingleCntr':'1','Shape':'1','Hole.Shape':'0','Hole.X':fmt(g['top_diameter_mm']),
        'Hole.Y':fmt(g['top_diameter_mm']),'Hole.Z':fmt(g['depth_mm']),
        'UseBndry':'1','Stagger':'0','Options':'0','StackHt':'0','ReadOnly':'1','Visible':'1',
        'Clearance':fmt(g['height_mm']),'Description':'Culsma custom Corning 3524 24-well candidate; not commissioned'}
    radius=g['bottom_diameter_mm']/2;slope=(g['top_diameter_mm']/2-radius)/g['depth_mm']
    equation='h*('+fmt(math.pi*radius*radius)+'+h*('+fmt(math.pi*radius*slope)+'+h*'+fmt(math.pi*slope*slope/3)+'))'
    container={'Segments':'1','1.Shape':'0','1.DX':fmt(g['bottom_diameter_mm']),
        '1.DY':fmt(g['top_diameter_mm']),'1.DZ':fmt(g['depth_mm']),
        '1.Min':'0','1.Max':fmt(g['depth_mm']),'1.EqnOfVol':equation,
        'Depth':fmt(g['depth_mm']),'Dim.Dx':fmt(g['top_diameter_mm']),'Dim.Dy':fmt(g['top_diameter_mm']),
        'Dim.Dz':'0','BaseMM':'1','Clearance':fmt(g['height_mm']),'ReadOnly':'1',
        'Shape':'0','LS':'1','LSHt':fmt(g['height_mm']),'UseBndry':'0','MaxDepth':'0',
        'TchBase':'0','TchOff':'0'}
    archive=HamiltonNativeArchiveInteractor()
    def encode(name,fields):
        return archive.wrap(bytes.fromhex('0200010001000000')+archive.write_section(HamiltonNativeSection(name,3,tuple(sorted(fields.items())))))
    return {RACK:encode('RECTRACK,default',rack),CONTAINER:encode('CONTAINER,default',container)}


def manifest():
    return {'model_id':MODEL,'manufacturer':'Corning','catalogue_numbers':['3524','3526','3527'],
        'definition_owner':'Culsma','definition_origin':'custom generated from published dimensions',
        'geometry':GEOMETRY,'position_order':'column-major, native 1..24; logical A1..D6',
        'native_volume_equation':'Frustum from published bottom/top diameter and depth; not sensor calibration',
        'nominal_capacity_uL':3400,'vendor_validation':'not_performed','physical_execution_supported':False,
        'external_requirements':['Matching custom rack and container definitions must be installed in VENUS before official validation',
            'Carrier seating, lid clearance, grasping and physical calibration remain unverified']}


def write_definitions(directory):
    directory=Path(directory)
    for relative,content in native_artifacts().items():
        target=directory.joinpath(*relative.split('\\'));target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(content)
    (directory/'Culsma/Corning_24_3400ul.json').write_text(json.dumps(manifest(),indent=2)+'\n')

if __name__=='__main__':
    write_definitions(Path(__file__).resolve().parents[1]/'src/culsma_driver_hamilton/labware')
