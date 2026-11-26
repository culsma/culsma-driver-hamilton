"""Pair a declared empty counterbalance plate with a native HiG batch."""
from .processing_labware_interactor import HamiltonProcessingLabwareInteractor
from .hsl_actions_interactor import hsl_string
from ..models import MethodPreparationError


class HamiltonCentrifugeBalanceInteractor:
    def validate(self, configuration, settings):
        balance = settings.get('balance_labware')
        if balance is None:
            return None
        if (not isinstance(balance, str) or not balance
                or balance in settings['labware']
                or settings.get('transport_profile') != 'native_instance_exchange_v1'
                or configuration.get('execution_strategy') != 'batch'):
            raise MethodPreparationError('HAM_HIG_BALANCE_CONFIGURATION_INVALID',
                                         'A distinct counterbalance plate requires native batch transport')
        plates = HamiltonProcessingLabwareInteractor()
        sample = plates.require_plate(configuration, settings['labware'], 'HAM_HIG_PLATE_BINDING_REQUIRED')
        counter = plates.require_plate(configuration, [balance], 'HAM_HIG_BALANCE_PLATE_REQUIRED')
        if (counter['model'] != sample['model']
                or (counter['carrier'], counter['site']) == (sample['carrier'], sample['site'])):
            raise MethodPreparationError('HAM_HIG_BALANCE_PLATE_REQUIRED',
                                         'Counterbalance must use the same plate model at a separate site')
        return balance

    def require_binding(self, settings, bindings):
        balance = settings.get('balance_labware')
        if balance is not None and not any(
                b.labware == balance and b.carrier_position is not None for b in bindings):
            raise MethodPreparationError('HAM_HIG_BALANCE_BINDING_REQUIRED',
                                         'Declare the empty counterbalance plate in the loading plan')

    def require_unused(self, settings, operations):
        """A counterbalance is equipment load, never a hidden experimental target."""
        balance = settings.get('balance_labware')
        if balance is None:
            return
        for operation in operations:
            ids = {b.reference.container_id for b in operation.bindings if b.labware == balance}
            intent = operation.intent
            refs = list(getattr(intent, 'targets', ()))
            if getattr(intent, 'target', None) is not None:
                refs.append(intent.target)
            refs += [a.source for a in getattr(intent, 'aliquots', ())]
            if any(ref.container_id in ids for ref in refs) or getattr(intent, 'labware', None) == balance:
                raise MethodPreparationError('HAM_HIG_BALANCE_IN_USE',
                                             'Counterbalance plate must remain unused by experimental operations')

    def load(self, labware, bucket):
        if bucket not in (0, 1) or type(bucket) is not int:
            raise ValueError('HiG bucket must be 0 or 1')
        return [
            f'Stopped(); HiGCheck("OPEN_FOR_LOAD_{bucket}",HSLHiGCentrifugeLib::OpenShield({bucket}));',
            f'Trace("[CULSMA_HIG_LOAD] LOAD_BEGIN bucket={bucket} labware=",{hsl_string(labware)});',
            f'TRANSPORTCONTROLLER::IPG_DeckToCentrifuge(ML_STAR,{hsl_string(labware)});',
            'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);',
            f'Trace("[CULSMA_HIG_LOAD] LOAD_RETURNED bucket={bucket} labware=",{hsl_string(labware)});',
            f'Stopped(); HiGCheck("CLOSE_AFTER_LOAD_{bucket}",HSLHiGCentrifugeLib::CloseShield());',
        ]

    def unload(self, labware, bucket):
        if bucket not in (0, 1) or type(bucket) is not int:
            raise ValueError('HiG bucket must be 0 or 1')
        return [
            f'Stopped(); HiGCheck("OPEN_FOR_UNLOAD_{bucket}",HSLHiGCentrifugeLib::OpenShield({bucket}));',
            f'Trace("[CULSMA_HIG_LOAD] UNLOAD_BEGIN bucket={bucket} labware=",{hsl_string(labware)});',
            f'TRANSPORTCONTROLLER::IPG_CentrifugeToDeck(ML_STAR,{hsl_string(labware)});',
            'TRANSPORTCONTROLLER::IPG_Park(ML_STAR);',
            f'Trace("[CULSMA_HIG_LOAD] UNLOAD_RETURNED bucket={bucket} labware=",{hsl_string(labware)});',
            f'Stopped(); HiGCheck("CLOSE_AFTER_UNLOAD_{bucket}",HSLHiGCentrifugeLib::CloseShield());',
        ]
