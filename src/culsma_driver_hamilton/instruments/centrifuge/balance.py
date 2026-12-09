"""Resolve sample and counterbalance roles for a native HiG cycle."""
from culsma_driver_hamilton.interactors.processing_labware_interactor import HamiltonProcessingLabwareInteractor
from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonCentrifugeBalanceInteractor:
    def validate(self, configuration, settings):
        samples = settings.get('labware')
        other = settings.get('balance_labware')
        if not isinstance(samples, list):
            raise MethodPreparationError('HAM_HIG_PLATE_BINDING_REQUIRED', 'Register the available plate sites')
        names = list(samples)
        if other is not None and other not in names:
            names.append(other)
        if (any(not isinstance(name, str) or not name for name in names)
                or len(set(names)) != len(names)):
            raise MethodPreparationError('HAM_HIG_BALANCE_CONFIGURATION_INVALID', 'Plate identities must be distinct')
        if other is not None and settings.get('transport_profile') != 'native_instance_exchange_v1':
            raise MethodPreparationError('HAM_HIG_BALANCE_CONFIGURATION_INVALID', 'Multiple plates require native batch transport')
        resolver = HamiltonProcessingLabwareInteractor()
        plates = [resolver.require_plate(configuration, [name], 'HAM_HIG_PLATE_BINDING_REQUIRED') for name in names]
        if settings.get('transport_profile') == 'native_instance_exchange_v1' and len(names) > 1 and (len({p['model'] for p in plates}) != 1
                or len({(p['carrier'], p['site']) for p in plates}) != len(names)):
            raise MethodPreparationError('HAM_HIG_BALANCE_PLATE_REQUIRED', 'Load matching plate models at distinct sites')

    def cycle_loading(self, settings, targets, bindings, plan=None):
        indexed = {b.reference.container_id: b for b in bindings}
        ids = {t.container_id for t in targets}
        if len(indexed) != len(bindings) or not ids or not ids <= indexed.keys():
            raise MethodPreparationError('HAM_HIG_TARGET_UNBOUND', 'Every resolved target must be bound')
        active = {indexed[key].labware for key in ids}
        if any(b.labware in active and (key not in ids or b.carrier_position is None)
               for key, b in indexed.items()):
            raise MethodPreparationError('HAM_HIG_PLATE_SCOPE_UNSUPPORTED',
                                         'All bound wells on each sample plate must be exposed together')
        installed = set(settings['labware'])
        if settings.get('balance_labware'):
            installed.add(settings['balance_labware'])
        if settings.get('transport_profile') != 'native_instance_exchange_v1':
            if len(active) != 1 or not active <= installed or plan is not None:
                raise MethodPreparationError('HAM_HIG_PLATE_SCOPE_UNSUPPORTED', 'Expected one compatible sample plate')
            return {'buckets': {'0': next(iter(active))}, 'roles': {'0': 'sample'}}
        buckets = plan.get('buckets') if isinstance(plan, dict) else None
        roles = plan.get('roles') if isinstance(plan, dict) else None
        if (not isinstance(buckets, dict) or buckets.keys() != {'0', '1'}
                or not all(isinstance(p, str) for p in buckets.values())
                or len(set(buckets.values())) != 2 or not set(buckets.values()) <= installed
                or not isinstance(roles, dict) or roles.keys() != buckets.keys()
                or roles['0'] != 'sample' or not active <= set(buckets.values())
                or any(roles[i] != ('sample' if p in active else 'counterbalance') for i, p in buckets.items())):
            raise MethodPreparationError('HAM_HIG_BALANCE_PLAN_REQUIRED', 'Expected an OS-checked opposing load plan for this spin')
        located = {b.labware for b in bindings if b.carrier_position is not None}
        if not set(buckets.values()) <= located:
            raise MethodPreparationError('HAM_HIG_BALANCE_BINDING_REQUIRED', 'Both rotor loads must be bound')
        return {'buckets': dict(buckets), 'roles': dict(roles)}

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
