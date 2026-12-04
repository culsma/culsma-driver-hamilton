"""Synthetic native geometry used only by independent local-model tests."""
from culsma_driver_hamilton.layout_models import HamiltonNativeSection


class SyntheticLabwareRepository:
    """Minimal numeric test geometry, not OEM archives or a vendor simulator."""

    def __init__(self, codec):
        self.codec, self.paths = codec, []

    def read(self, path):
        self.paths.append(path)
        if path.endswith('VStarWasteBlock_Config.tml'):
            data = {'Dim.Dx': '20', 'Dim.Dy': '471.5', 'Site.Cnt': '3',
                    'Site.1.Id': '16', 'Site.2.Id': '10', 'Site.3.Id': '3',
                    'Site.2.X': '4.6', 'Site.2.Y': '93.6', 'Site.2.Z': '87.5',
                    'Site.3.X': '33.5', 'Site.3.Y': '93.6', 'Site.3.Z': '100.5'}
            section = HamiltonNativeSection('TEMPLATE,default', 1, tuple(data.items()))
            return self.codec.wrap(bytes.fromhex('0200010001000000') + self.codec.write_section(section))
        if path.endswith('VStarWaste_8Pos.rck'):
            data = {'Rows': '8', 'Columns': '1', 'BndryX': '6', 'BndryY': '6', 'Dim.Dx': '20', 'Dim.Dy': '99.5',
                    'PropertyCnt': '2', 'Property.1': 'MlStarIsDefaultWasteRack', 'PropertyValue.1': '1',
                    'Property.2': 'MlStarIsWasteRack', 'PropertyValue.2': '1',
                    'IX.First': '1', 'IX.Inc': '1', 'IX.Index': '0', 'IX.Start': '0'}
            section = HamiltonNativeSection('RECTRACK,default', 1, tuple(data.items()))
            return self.codec.wrap(bytes.fromhex('0200010001000000') + self.codec.write_section(section))
        if path.endswith('StarPlusCore96Waste.rck'):
            data = {'Rows': '8', 'Columns': '12', 'BndryX': '11.7', 'BndryY': '9.8',
                    'Dim.Dx': '127.8', 'Dim.Dy': '82.6', 'IX.First': '1', 'IX.Inc': '1',
                    'IX.Index': '0', 'IX.Start': '0', 'PropertyCnt': '2',
                    'Property.1': 'MlStarIsDefaultWasteRack', 'PropertyValue.1': '1',
                    'Property.2': 'MlStarIsCore96WasteRack', 'PropertyValue.2': '1'}
            # OEM waste definitions may have an audit section before geometry.
            audit = HamiltonNativeSection('HxPars,AuditTrailData', 1, ())
            section = HamiltonNativeSection('RECTRACK,default', 1, tuple(data.items()))
            return self.codec.wrap(bytes.fromhex('0200010002000000') + self.codec.write_section(audit)
                                   + self.codec.write_section(section))
        carrier = path.endswith('.tml')
        if carrier:
            # Independent native numeric fixtures; site IDs deliberately permuted.
            carriers = {
                'CAR_HHS_3DWP': (7, '157.5', '15.25', [373.5,255.05,135.05,15.05], '78.5', [1,2,3,4]),
                'CAR_5DWP': (6, '135', '4', [392.5, 296.5, 200.5, 104.5, 8.5], '78.5', [1, 2, 3, 4, 5]),
                'CAR_5TIP': (6, '135', '6.3', [394.2, 298.2, 202.2, 106.2, 10.2], '114.7', [1, 2, 3, 4, 5]),
                'RGT_CAR_5R60_A00': (1, '22.5', '1.25', [198.5, 102.5, 6.5, 390.5, 294.5], '63.2', [3, 4, 5, 1, 2]),
                'RGT_CAR_4R200_A00': (2, '45', '3.75', [122.8, 1.8, 364.8, 243.8], '34.1', [3, 4, 1, 2]),
                'TIP_CAR_288_HTF_C00': (4, '90', '3.7', [36.3, 328.3, 182.3], '114.7', [3, 1, 2]),
                'TIP_CAR_288_HTF_B00': (5, '112.5', '17.1', [36.25, 328.25, 182.25], '115.15', [3, 1, 2]),
                'PLT_CAR_L5FLEX_MD_A00': (7, '157.5', '15.25', [200.5, 104.5, 8.5, 392.5, 296.5], '115.8', [3, 4, 5, 1, 2]),
            }
            model = path.rsplit('\\', 1)[-1][:-4]
            width, dx, x, ys, z, ids = carriers[model]
            data = {'PropertyCnt': '1', 'Property.1': 'MlStarCarWidthAsT',
                    'PropertyValue.1': str(width), 'Dim.Dx': dx, 'Dim.Dy': '497', 'Site.Cnt': str(len(ys))}
            for index, (y, site_id) in enumerate(zip(ys, ids), 1):
                data.update({f'Site.{index}.Id': str(site_id), f'Site.{index}.X': x,
                             f'Site.{index}.Y': str(y), f'Site.{index}.Z': z})
        else:
            racks = {
                'ABg_96_VB_DWP_2200ul': ('86', '14', '11.5', '8', '12'),
                'Ham_DW_Rgt_96_L': ('86', '13', '11.5', '8', '12'),
                'ST_L': ('82.6', '11.7', '9.8', '8', '12'),
                'HTF_L': ('82.6', '11.7', '9.8', '8', '12'),
                'htf_p': ('122.4', '9.8', '11.7', '12', '8'),
                'RGT_200ml_A00': ('117.5', '18.75', '16.75', '8', '1'),
            }
            if path.endswith('rgt_cont_60ml_BC_A00.rck'):
                data = {'Dim.Dx': '37.5', 'Dim.Dy': '89.9', 'BndryX': '10', 'BndryY': '79.25', 'HoleCnt': '8',
                        'IX.First': '1', 'IX.Inc': '1', 'IX.Index': '0', 'IX.Start': '0'}
                for n, y in enumerate([0, -9, -18, -27, -41.5, -50.5, -59.5, -68.5], 1):
                    data.update({f'{n}.ID': str(n), f'{n}.X': '0', f'{n}.Y': str(y)})
                section = HamiltonNativeSection('RECTRACK,default', 1, tuple(data.items()))
                return self.codec.wrap(bytes.fromhex('0300010001000000') + self.codec.write_section(section))
            model = path.rsplit('\\', 1)[-1][:-4]
            dy, bx, by, rows, columns = racks[model]
            data = {'Dim.Dx': '127.8', 'Dim.Dy': dy, 'BndryX': bx, 'BndryY': by, 'Rows': rows, 'Columns': columns,
                    'IX.First': '1', 'IX.Inc': '1', 'IX.Index': '0', 'IX.Start': '0'}
            if model == 'ABg_96_VB_DWP_2200ul':
                data.update({'Dim.Dx':'127','IX.Inc':'0','IX.Index':'1'})
        section = HamiltonNativeSection('TEMPLATE,default' if carrier else 'RECTRACK,default', 1, tuple(data.items()))
        return self.codec.wrap(bytes.fromhex('0200010001000000') + self.codec.write_section(section))

class ProgramBundleFixture:
    @staticmethod
    def inputs():
        layout = {'schema':'hamilton_layout_proposal_v1','deck_model':'STAR-54',
            'carriers': {'reagents':{'model':'RGT_CAR_5R60_A00','track':'1'},
                         'plates':{'model':'CAR_5DWP','track':'4'},'tip_carrier':{'model':'CAR_5TIP','track':'10'}},
            'labware': {'source':{'model':'RGT_CONT_60ML_BC_A00','carrier':'reagents','site':'1'},
                        'target':{'model':'Ham_DW_Rgt_96_L','carrier':'plates','site':'1'},
                        'tips':{'model':'HTF_L','carrier':'tip_carrier','site':'1'}}}
        declarations = [{'container_id':name,'allocation_id':f'alloc_{name}','kind':'tube','capacity_uL':2000}
                        for name in ('resolved_source','resolved_target')]
        program = {'containers':declarations,
            'material_snapshots':[{'resolved_source':200,'resolved_target':0}, {'resolved_source':100,'resolved_target':100}],
            'transfers':[{'step_id':'transfer_1','target':{'container_id':'resolved_target'},
                'aliquots':[{'source':{'container_id':'resolved_source'},'volume_uL':100}],
                'span':None,'requirements':[],'constraint_options':[],'environment_requirements':[]}]}
        execution = {'environment_id':'offline_test','channel':{'id':'channel1','index':1,'min_volume_uL':10,
            'max_volume_uL':300,'volume_resolution_uL':0.1},'liquid_class':'Water',
            'tips':{'labware':'tips','available_positions':['1','2']},
            'waste':{'model':'ml_star2_universal_waste_8pos','carrier_origin_mm':[1364.5,102,100],'position':'1'},
            'pipetting':{'aspiration_height_mm':2.5,'dispense_height_mm':5,'channel_use':2,'dispense_mode':1},
            'capacities_uL':{'source':60000,'target':2000}}
        bindings = [{'container_id':'resolved_source','allocation_id':'alloc_resolved_source','labware':'source'},
                    {'container_id':'resolved_target','allocation_id':'alloc_resolved_target','labware':'target','position':'1'}]
        return program, layout, execution, bindings


def multichannel_inputs(count=8, volumes=None):
    program,layout,execution,bindings=ProgramBundleFixture.inputs()
    layout['labware']['source']={'model':'Ham_DW_Rgt_96_L','carrier':'plates','site':'2'}
    execution['capacities_uL']['source']=2000
    execution['tips']['available_positions']=[str(i+1) for i in range(count)]
    execution['channel'].update(installed_indices=list(range(1,9)),available_indices=list(range(1,9)))
    program={'containers':[],'transfers':[],'material_snapshots':[],'channel_batches':{
        'schema':'culsma_channel_batches_v1','batches':[]}}
    bindings=[]
    for i in range(count):
        for role in ('source','target'):
            identity=f'{role}{i}'
            program['containers'].append({'container_id':identity,'allocation_id':identity,'kind':'tube','capacity_uL':2000})
            bindings.append({'container_id':identity,'allocation_id':identity,'labware':role,'position':str(i+1)})
        program['transfers'].append({'step_id':f'step{i}','target':{'container_id':f'target{i}'},
            'aliquots':[{'source':{'container_id':f'source{i}'},'volume_uL':volumes[i] if volumes else 50}],
            'span':None,'requirements':[],'constraint_options':[],'environment_requirements':[]})
    for i in range(0,count,8):
        program['channel_batches']['batches'].append([{'step_id':f'step{n}','channel':n-i+1} for n in range(i,min(i+8,count))])
    return program,layout,execution,bindings
