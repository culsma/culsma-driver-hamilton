"""Explicit passive-rack local profile; no invented vendor magnetic commands."""
from copy import deepcopy, copy
from dataclasses import asdict, replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import PureWindowsPath
import re
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError
from culsma_driver_hamilton.processing_models import HamiltonMagneticIntent, PreparedHamiltonMagnetic
from culsma_driver_hamilton.operations import ResolvedContainerRef


class HamiltonMagneticConfigurationInteractor:
    def validate(self, configuration):
        value=configuration.get('processing',{}).get('magnet')
        if value is None:return None
        from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
        if isinstance(value, dict):
            value = HamiltonProcessingLabwareInteractor().resolve(configuration, value, 'HAM_MAGNETIC_PLATE_BINDING_REQUIRED')
        required={'module_id','labware','kind','execution'}
        # Old snapshots carried a mirrored height; validate it when present.
        if isinstance(value, dict) and 'aspirate_height_mm' in value:
            required.add('aspirate_height_mm')
        height = configuration['execution']['pipetting']['aspiration_height_mm']
        if (not isinstance(value,dict)
                or value.get('execution') not in ('local_model_only','venus_simulation')
                or (value.get('execution') == 'local_model_only' and configuration.get('mode') != 'simulation')
                or set(value)!=required | ({'placement'} if value.get('execution')=='venus_simulation' else set())
                or value.get('kind')!='passive_rack'
                or not isinstance(value.get('module_id'),str) or re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*',value['module_id']) is None
                or not isinstance(value.get('labware'),list)
                or any(name not in configuration.get('well_positions', {}) for name in value['labware'])
                or type(height) not in (int,float) or not isfinite(height)
                or type(value.get('aspirate_height_mm', height)) not in (int,float)
                or value.get('aspirate_height_mm', height) != height):
            raise MethodPreparationError('HAM_MAGNETIC_LOCAL_PROFILE_REQUIRED','Explicit local passive-rack profile and matching aspiration height required')
        if value['execution']=='venus_simulation':
            self.validate_native(configuration, value)
            value['labware'] = HamiltonProcessingLabwareInteractor().native_candidates(
                configuration, value['labware'], 'ABg_96_VB_DWP_2200ul', 0)
        return deepcopy(value)

    def validate_native(self, configuration, settings):
        """Require the accepted native geometry and final-only execution explicitly."""
        placement=settings['placement']
        layout=configuration['layout']
        from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
        models = HamiltonProcessingLabwareInteractor().compatible_models(configuration,
            configuration['processing']['magnet'], 'HAM_MAGNETIC_LAYOUT_UNSUPPORTED')
        if isinstance(placement, dict) and 'installation_id' in placement:
            from culsma_driver_hamilton.interactors.hardware_resolution_interactor import HamiltonHardwareResolutionInteractor
            if set(placement) != {'carrier', 'site', 'installation_id'}:
                raise MethodPreparationError('HAM_HARDWARE_INSTALLATION_INVALID', 'Use a configured installation reference')
            HamiltonHardwareResolutionInteractor().resolve(configuration)
            return
        if (configuration.get('execution_strategy')!='batch'
                or configuration.get('motion') is not None
                or not isinstance(placement,dict)
                or not {'carrier','site'}<=set(placement)
                or set(placement)-{'carrier','site','definition_reference'}
                or not isinstance(placement['carrier'],str)
                or placement['site'] not in ('1','2','3','4')
                or layout.get('schema') not in ('hamilton_layout_proposal_v1', 'hamilton_layout_instances_v1')):
            raise MethodPreparationError('HAM_MAGNETIC_NATIVE_PROFILE_REQUIRED',
                'VENUS passive magnet requires batch execution and an explicit carrier/site')
        if layout['schema'] == 'hamilton_layout_instances_v1':
            rows = {row['id']: row for row in layout['layout']['objects']}
            carrier = rows.get(placement['carrier'], {})
            occupied = any(p['parent'] == placement['carrier'] and p['site'] == placement['site'] for p in rows.values())
            occupied |= any(p['site'] == placement['site'] for c in layout['layout'].get('diagram', {}).get('scene', {}).get('carriers', [])
                            if c['id'] == placement['carrier'] for p in c['placements'])
        else:
            carrier=layout['carriers'].get(placement['carrier'],{})
            occupied = any(p['carrier']==placement['carrier'] and p['site']==placement['site']
                           for p in layout['labware'].values())
        if (carrier.get('model')!='CAR_HHS_3DWP' or models != ['ABg_96_VB_DWP_2200ul']
                or occupied):
            raise MethodPreparationError('HAM_MAGNETIC_LAYOUT_UNSUPPORTED',
                'Use an empty CAR_HHS_3DWP site and an ABgene 2.2 mL plate')
        reference=placement.get('definition_reference')
        if reference is not None and (not isinstance(reference,str)
                or any(c in reference for c in ('"','\r','\n','\x00'))
                or not PureWindowsPath(reference).is_absolute()
                or PureWindowsPath(reference).name!='Alpaqua_MagEx.tml'):
            raise MethodPreparationError('HAM_MAGNETIC_DEFINITION_REFERENCE_INVALID',
                'Use an absolute Windows path to the pinned Alpaqua_MagEx.tml')

    def capabilities(self, configuration):
        s=self.validate(configuration)
        if s is None:return {}
        return {'magnetic_separation':{s['module_id']:{'labware':s['labware'],
            'condition_release':'driver_managed_removal','batch_condition_release':True,
            'simulation_fidelity':('local_model_only' if s['execution']=='local_model_only' else 'vendor_control_flow_only'),
            'physical_execution_supported':s['execution']!='local_model_only'}}}


class HamiltonMagneticInteractor:
    def __init__(self, configuration, revision, backend):
        self.settings=HamiltonMagneticConfigurationInteractor().validate(configuration)
        self.revision,self.backend=revision,backend

    def require_backend(self):
        if self.settings is not None:
            capability=('supports_local_magnetic' if self.settings['execution']=='local_model_only'
                        else 'supports_native_magnetic')
            if getattr(self.backend,capability,False) is not True:
                raise MethodPreparationError('HAM_MAGNETIC_LOCAL_BACKEND_REQUIRED' if capability=='supports_local_magnetic'
                    else 'HAM_MAGNETIC_NATIVE_BACKEND_REQUIRED',
                    'Use the explicitly selected magnetic execution backend; no automatic fallback')

    def prepare_batch(self, device, step_id, operations):
        """Compile with the backend already selected by OS; never fall back."""
        self.require_backend()
        if self.settings['execution']=='local_model_only':
            if device.configuration.get('simulation_clock') is not None:
                raise MethodPreparationError('HAM_SIMULATION_CLOCK_INVALID', 'Accelerated native clock requires a VENUS simulation backend')
            return HamiltonLocalMagneticBatchInteractor(device).prepare(step_id,operations)
        if (device.configuration.get('simulation_clock') is not None
                or getattr(device.backend, 'batch_renderer', None) is not None):
            return device.execution_batches.prepare(step_id, operations)
        if not any(getattr(op.intent,'capability',None)=='magnetic_separation'
                   or getattr(op.intent,'producer_step_id',None) is not None for op in operations):
            return device.execution_batches.prepare(step_id,operations)
        if any(getattr(op.intent, 'capability', None) in ('thermal_hold', 'orbital_shake', 'centrifuge') for op in operations):
            return device.execution_batches.prepare(step_id, operations)
        from culsma_driver_hamilton.instruments.magnet.method import HamiltonPassiveMagnetMethodInteractor
        placement=self.settings['placement']
        plan=HamiltonPassiveMagnetMethodInteractor(device).prepare(step_id,operations,
            placement['carrier'],placement['site'],placement.get('definition_reference'))
        device.backend.validate(plan)
        return plan

    def convert(self, intent):
        release=getattr(intent,'producer_step_id',None)
        return HamiltonMagneticIntent(intent.step_id,tuple(ResolvedContainerRef(t.container_id) for t in intent.targets),
            getattr(intent,'duration_seconds',0),release)

    def operation_plate(self, intent, bindings):
        from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
        if not bindings and getattr(intent, 'producer_step_id', None) is not None:
            # Stepwise condition cleanup has the producer identity, but no
            # binding map. Recover its actual retained load from durable state.
            if self.settings['execution'] == 'local_model_only':
                state = self.backend.snapshot()['state']
                plates = [name for name, location in state['plate_locations'].items()
                          if location == 'module:' + self.settings['module_id']]
                if (state['magnetic_producer'] == intent.producer_step_id
                        and len(plates) == 1 and plates[0] in self.settings['labware']):
                    return plates[0]
            raise MethodPreparationError('HAM_MAGNETIC_PRODUCER_REQUIRED', 'Release requires the recorded retained load')
        return HamiltonProcessingLabwareInteractor().select(intent.targets, bindings, self.settings['labware'],
                                                             'HAM_MAGNETIC_TARGET_UNSUPPORTED')

    def commands(self, intent, bindings):
        if self.settings is None:raise MethodPreparationError('HAM_MAGNETIC_NOT_CONFIGURED','Configure a local magnetic profile')
        s=self.settings
        plate=self.operation_plate(intent, bindings)
        common={'labware':plate,'module_id':s['module_id']}
        if intent.producer_step_id is not None:
            if not isinstance(intent.producer_step_id,str) or not intent.producer_step_id:
                raise MethodPreparationError('HAM_MAGNETIC_PRODUCER_REQUIRED','Release requires a producer')
            return [{'kind':'magnetic_remove',**common,'producer':intent.producer_step_id}]
        targets={t.container_id for t in intent.targets};indexed={b.reference.container_id:b for b in bindings}
        if (not targets or not targets<=set(indexed) or any(indexed[t].labware!=plate for t in targets)
                or type(intent.duration_seconds) not in (int,float) or not isfinite(intent.duration_seconds)
                or not 0<intent.duration_seconds<=3600):
            raise MethodPreparationError('HAM_MAGNETIC_TARGET_UNSUPPORTED','One explicitly bound plate and a bounded wait are required')
        return [{'kind':'magnetic_dock',**common,'producer':intent.step_id},
                {'kind':'magnetic_wait',**common,'producer':intent.step_id,'seconds':intent.duration_seconds}]

    def artifact(self, commands, completion_unit='operation'):
        content=(json.dumps({'schema':'culsma_hamilton_local_magnetic_v1','local_model_only':True,
                            'completion_unit':completion_unit,'commands':commands},sort_keys=True,allow_nan=False)+'\n').encode()
        return MethodArtifact('magnetic_local_generated.json','application/json',content,sha256(content).hexdigest())

    def prepare(self, intent, bindings):
        self.require_backend()
        if self.settings is not None and self.settings['execution']!='local_model_only':
            raise MethodPreparationError('HAM_MAGNETIC_BATCH_REQUIRED', 'Native magnet actions require one complete batch')
        value=self.convert(intent)
        artifact=self.artifact(self.commands(value,bindings))
        release=value.producer_step_id is not None
        report={'entrypoint':artifact.name,'operation_kind':'magnetic_release' if release else 'magnetic_separation',
            'local_model_only':True,'simulation_fidelity':'local_model_only','module_id':self.settings['module_id'],
            'labware':self.operation_plate(value, bindings),'request':asdict(value),'vendor_validation':'not_performed'}
        plan=PreparedHamiltonMagnetic(value,(artifact,),report,self.revision)
        self.backend.validate(plan)
        return plan

    def describe(self, plan):
        if not isinstance(plan,PreparedHamiltonMagnetic) or plan.configuration_revision!=self.revision:
            raise MethodPreparationError('HAM_MAGNETIC_PLAN_STALE','Magnetic configuration changed')
        release=plan.intent.producer_step_id is not None
        value={**deepcopy(plan.report),'step_id':plan.intent.step_id,'resource_requirements':{},
            'artifact_hashes':{a.name:a.sha256 for a in plan.artifacts},'execution_status':'prepared'}
        if not release:value['retained_condition']={'kind':'magnetic_field','release_kind':'driver_managed_removal',
            'targets':[t.container_id for t in plan.intent.targets]}
        return value

    def prepare_transfer(self, device, intent, bindings, expected_material=()):
        if self.settings['execution']!='local_model_only':
            raise MethodPreparationError('HAM_MAGNETIC_BATCH_REQUIRED', 'Native supernatant transfer requires one complete batch')
        from culsma_driver_hamilton.device_models import PreparedHamiltonTransfer
        producer=self.transfer(intent)
        converted=device.convert_intent(intent)
        native=device.prepare_method(converted,(converted,),bindings,validate=False,
                                     expected_material=expected_material, mounted=True)
        command={'kind':'transfer','prefix':'transfer_0/','entrypoint':native.report['entrypoint'],'producer':producer}
        artifact=self.artifact([command])
        artifacts=(artifact,*(replace(a,name='transfer_0/'+a.name) for a in native.artifacts))
        report={**native.report,'entrypoint':artifact.name,'local_model_only':True,'simulation_fidelity':'local_model_only'}
        result=PreparedHamiltonTransfer(converted,artifacts,report,native.configuration_revision,native.mode,
            native.tip_resource,native.tip_count,native.start_tip_index)
        self.backend.validate(result)
        return result

    def prepare_channel_group(self, device, group_id, intents, bindings, expected_material, batches):
        """One retained-field check surrounds the group's real channel method."""
        if self.settings['execution'] != 'local_model_only':
            raise MethodPreparationError('HAM_MAGNETIC_BATCH_REQUIRED', 'Native magnetic processing uses the complete batch')
        from culsma_driver_hamilton.device_models import HamiltonTransferGroupIntent
        producers = {self.transfer(intent) for intent in intents}
        if len(producers) != 1 or None in producers:
            raise MethodPreparationError('HAM_MAGNETIC_PRODUCER_REQUIRED', 'Group members must refer to the current separation')
        members = tuple(device.convert_intent(intent) for intent in intents)
        native = device.prepare_method(HamiltonTransferGroupIntent(group_id,members),members,bindings,
            validate=False,expected_material=expected_material,mounted=True,channel_batches=batches)
        artifact = self.artifact([{'kind':'transfer','prefix':'transfer_0/',
            'entrypoint':native.report['entrypoint'],'producer':next(iter(producers))}])
        prepared = replace(native, artifacts=(artifact,*(replace(a,name='transfer_0/'+a.name) for a in native.artifacts)),
                           report={**native.report,'entrypoint':artifact.name,'local_model_only':True})
        self.backend.validate(prepared)
        return prepared

    @staticmethod
    def is_flowthrough(intent):
        return (getattr(intent, 'producer_step_id', None) is not None
                and getattr(intent, 'selection_kind', None) is None)

    def transfer(self, intent):
        if getattr(intent, 'selection_kind', None) in ('pipette_mix', 'centrifuge_supernatant'):
            return None
        producer=getattr(intent,'producer_step_id',None)
        if (producer is not None and getattr(intent,'selection_kind',None) is not None
                or intent.requirements or intent.constraint_options or intent.environment_requirements):
            raise MethodPreparationError('HAM_MAGNETIC_TRANSFER_REQUIREMENT_UNSUPPORTED','This profile only supports explicit unconstrained local flowthrough')
        return producer


class HamiltonLocalMagneticBatchInteractor:
    def __init__(self, device):self.device=device

    def prepare(self, step_id, operations):
        from culsma_driver_hamilton.execution_batch_models import PreparedHamiltonExecutionBatch, HamiltonExecutionBatchIntent
        d=self.device;projected=copy(d);commands=[];artifacts=[];tip_count=0
        batches=operations[0].description.get('channel_batches',{}).get('batches',[])
        from culsma_driver_hamilton.instruments.pipetting.channel_batch_emission import HamiltonChannelBatchEmission
        groups=HamiltonChannelBatchEmission.statement_groups(batches)
        starts={group[0][0]['step_id']:group for group in groups}
        grouped={m['step_id'] for group in groups for batch in group for m in batch if m['step_id']!=group[0][0]['step_id']}
        by_step={op.intent.step_id:op for op in operations}
        for index,op in enumerate(operations):
            intent=op.intent
            if intent.step_id in grouped:
                continue
            if getattr(op, 'method', None) is not None:
                raise MethodPreparationError('HAM_STEP_PROFILE_UNSUPPORTED', 'Step method bindings have been retired')
            if hasattr(intent,'aliquots'):
                producer=d.magnetic.transfer(intent)
                converted=d.convert_intent(intent)
                group=starts.get(intent.step_id)
                identities=dict.fromkeys(m['step_id'] for batch in group for m in batch) if group else ()
                members=tuple(d.convert_intent(by_step[identity].intent) for identity in identities) if group else (converted,)
                prepared=projected.prepare_method(converted,members,op.bindings,validate=False,
                    expected_material=getattr(op, "expected_material", ()), mounted=producer is not None,
                    channel_batches={'schema':'culsma_channel_batches_v1','batches':list(group)} if group else None)
                prefix=f'transfer_{index}/'
                artifacts.extend(replace(a,name=prefix+a.name) for a in prepared.artifacts)
                commands.append({'kind':'transfer','prefix':prefix,'entrypoint':prepared.report['entrypoint'],
                                 'producer':producer})
                projected.next_tip_index+=prepared.tip_count;tip_count+=prepared.tip_count
            elif getattr(intent,'capability',None)=='magnetic_separation' or hasattr(intent,'producer_step_id'):
                commands.extend(d.magnetic.commands(d.magnetic.convert(intent),op.bindings))
            else:raise MethodPreparationError('HAM_MAGNETIC_BATCH_OPERATION_UNSUPPORTED','Only local magnetic processing and transfers are supported')
        artifact=d.magnetic.artifact(commands,'batch');artifacts.insert(0,artifact)
        ids=tuple(op.intent.step_id for op in operations)
        report={'entrypoint':artifact.name,'operation_kind':'execution_batch','member_step_ids':list(ids),
                'planned_tip_consumption':tip_count,'tip_load_id':d.tip_load_id,'local_model_only':True,
                'simulation_fidelity':'local_model_only','vendor_validation':'not_performed',
                'requests':[{'step_id':op.intent.step_id,'kind':op.description.get('operation_kind','transfer'),
                             'intent':asdict(op.intent)} for op in operations]}
        plan=PreparedHamiltonExecutionBatch(HamiltonExecutionBatchIntent(step_id,ids),tuple(artifacts),report,
            d.revision,'simulation',d.tip_resource,tip_count,d.next_tip_index,None,None)
        d.backend.validate(plan)
        return plan
