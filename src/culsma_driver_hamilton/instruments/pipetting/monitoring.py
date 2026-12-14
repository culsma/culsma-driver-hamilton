"""Explicit monitoring policy and shared HSL instrumentation for channel transfers."""
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import json
from math import isfinite

from culsma_driver_hamilton.instruments.pipetting.aspiration.selection import NativeAspirateMode
from culsma_driver_hamilton.models import MethodArtifact, MethodPreparationError


class AspirationMonitoring(str, Enum):
    DISABLED = 'disabled'
    MAD_1000UL = 'mad_1000ul'


class LiquidLevelDetection(str, Enum):
    FIXED_HEIGHT = 'fixed_height'
    CAPACITIVE = 'capacitive'


@dataclass(frozen=True)
class PipettingMonitoring:
    aspiration: AspirationMonitoring = AspirationMonitoring.DISABLED
    liquid_level: LiquidLevelDetection = LiquidLevelDetection.FIXED_HEIGHT
    submerge_depth_mm: float = 0
    native_results: bool = False

    @property
    def enabled(self):
        return self.native_results or self.aspiration != AspirationMonitoring.DISABLED or self.liquid_level != LiquidLevelDetection.FIXED_HEIGHT

    def validate(self):
        if (type(self.native_results) is not bool or not isinstance(self.aspiration, AspirationMonitoring)
                or not isinstance(self.liquid_level, LiquidLevelDetection)
                or type(self.submerge_depth_mm) not in (int, float)
                or not isfinite(self.submerge_depth_mm)
                or not 0 <= self.submerge_depth_mm <= 10
                or (self.liquid_level == LiquidLevelDetection.CAPACITIVE and self.submerge_depth_mm <= 0)
                or (self.liquid_level == LiquidLevelDetection.FIXED_HEIGHT and self.submerge_depth_mm != 0)):
            raise MethodPreparationError('HAM_MONITORING_INVALID', 'Explicit monitoring enums and immersion depth required')

    @classmethod
    def parse(cls, value):
        if value is None:
            return cls()
        if not isinstance(value, dict) or set(value) not in ({'aspiration', 'liquid_level', 'submerge_depth_mm'},
                {'aspiration', 'liquid_level', 'submerge_depth_mm', 'native_results'}):
            raise MethodPreparationError('HAM_MONITORING_INVALID', 'Expected aspiration, liquid_level and submerge_depth_mm')
        try:
            result = cls(AspirationMonitoring(value['aspiration']), LiquidLevelDetection(value['liquid_level']), value['submerge_depth_mm'], value.get('native_results', False))
        except (TypeError, ValueError) as error:
            raise MethodPreparationError('HAM_MONITORING_INVALID', 'Unsupported monitoring mode') from error
        result.validate()
        return result

    def as_dict(self):
        return {'aspiration': self.aspiration.value, 'liquid_level': self.liquid_level.value,
                'submerge_depth_mm': self.submerge_depth_mm, **({'native_results': True} if self.native_results else {})}


class HamiltonPipettingMonitoringEmitter:
    """Use installed Hamilton libraries; never infer volume from a step return."""
    def headers(self):
        # Keep return parsing in one HSL function. Inlining it for every active
        # channel makes the VENUS interpreter overflow its statement stack.
        return ['#include "HSLML_STARLib.hsl"', '#include "HSLMlStarStepReturnLib.hsl"',
                'variable monitoringError(0),monitoringPhaseError(0);',
                'namespace CulsmaMonitoring {',
                'function CheckChannel(device deviceRef, variable results[], variable token, variable channel) variable {',
                'variable value(""),position(0),resultError(0),index(0),matches(0);',
                'if(results.GetSize()<3) { Trace("[CULSMA] BODY_ERROR missing_step_return"); return(-1); }',
                'value=results.GetAt(2);',
                'Trace("[CULSMA_NATIVE] ",token," value=",value);',
                'StepReturn::SetFieldDelimiterEx(deviceRef);',
                'StepReturn::SetBlockDelimiterEx(deviceRef);',
                'for(index=1;index<=StepReturn::GetNumberOfPositions(value);index++) {',
                'if(StepReturn::GetPosition(index,value)==channel) { matches++; }',
                '}',
                'if(matches!=1) { Trace("[CULSMA] BODY_ERROR ambiguous_step_return"); return(-1); }',
                'position=StepReturn::GetPositionFromNum(channel,value);',
                'resultError=StepReturn::GetMainError(position,value);',
                'Trace("[CULSMA_PIPETTING] RESULT ",token," error=",resultError);',
                'return(resultError);',
                '} }']

    def before(self, action, profile):
        from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
        if not profile.monitoring.enabled:
            return []
        token = self.token(action)
        lines = []
        if (action.native_action == 'aspirate' and profile.monitoring.aspiration == AspirationMonitoring.MAD_1000UL
                and not (action.stroke.aspiration and action.stroke.aspiration.mode == 'aspirate_all')):
            if not 50 <= action.stroke.volume_uL <= 1000:
                raise MethodPreparationError('HAM_MAD_VOLUME_UNSUPPORTED', 'MAD baseline requires 50–1000 uL per fresh-tip aspiration')
            lines += ['HSLML_STAR::AspirationMonitoring_1000ulChannel_On(ML_STAR);']
        lines += [f'Trace({hsl_string("[CULSMA_PIPETTING] BEGIN " + token)});']
        return lines

    def after(self, action, profile, *, cleanup=False, defer_failure=False):
        from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
        if not profile.monitoring.enabled:
            return []
        token = self.token(action)
        failure = 'Cleanup(); abort;' if cleanup else 'abort;'
        return [
            f'monitoringError=CulsmaMonitoring::CheckChannel(ML_STAR,stepResults,{hsl_string(token)},{profile.channel_index});',
            'if(monitoringError<0) { ' + failure + ' }',
            ('if(monitoringError!=0) { monitoringPhaseError=1; }' if defer_failure else
             'if(monitoringError!=0) { Trace("[CULSMA] BODY_ERROR pipetting_monitoring_failed"); ' + failure + ' }'),
        ]

    def token(self, action):
        return sha256((action.stroke.action_id + ':' + action.native_action).encode()).hexdigest()[:24]

    def contract(self, fragments, profile):
        actions = []
        for fragment in fragments:
            for action in fragment.actions:
                binding = next(b for b in fragment.sequences if b.stroke_index == action.stroke_index
                    and b.symbol.startswith({'aspirate':'source','dispense':'target','tip_pickup':'tip','tip_eject':'waste'}[action.native_action]))
                actions.append({'token': self.token(action), 'step_id': fragment.plan.step_id,
                    'stroke_id': action.stroke.action_id, 'action': action.native_action,
                    'channel': str(action.channel_index), 'labware': binding.position.labware_id,
                    'position': binding.position.position, 'volume_uL': action.stroke.volume_uL,
                    'tip_index': action.stroke.tip_index})
                actions[-1].update(action.report_fields)
                if action.native_action == 'aspirate':
                    arguments = {argument.name: argument.value for argument in action.arguments}
                    if arguments['aspirateMode'] == NativeAspirateMode.ASPIRATE_ALL:
                        actions[-1]['aspiration_mode'] = 'aspirate_all'
                        if action.stroke.aspiration is not None:
                            actions[-1].update(action.stroke.aspiration.emptying_report())
                    actions[-1].update(liquid_level='capacitive' if arguments['capacitiveLLD'] else 'fixed_height',
                                       liquid_height_mm=None if arguments['liquidFollowing'] else arguments['liquidHeight'])
                    if 'livePolicy' in arguments:
                        actions[-1].update(liquid_level='detected_then_selected', liquid_height_mm=None)
        if len({a['token'] for a in actions}) != len(actions):
            raise MethodPreparationError('HAM_MONITORING_INVALID', 'Duplicate action identity')
        value = {'schema':'hamilton_pipetting_monitoring_v1', 'policy':profile.monitoring.as_dict(),
                 'enabled':profile.monitoring.enabled, 'actions':actions, 'volume_measured':False}
        content = json.dumps(value, sort_keys=True).encode()
        return MethodArtifact('pipetting-monitoring.json', 'application/json', content, sha256(content).hexdigest())


def liquid_verification(evidence):
    """Project vendor evidence to a driver-independent result annotation."""
    native = evidence.get('physical_receipt') or evidence.get('simulation_receipt') or evidence
    pipetting = native.get('pipetting') if isinstance(native, dict) else None
    if not isinstance(pipetting, dict):
        return None
    return {'aspiration':'passed' if pipetting.get('status') == 'passed' else 'unverified',
            'volume_measured':False}
