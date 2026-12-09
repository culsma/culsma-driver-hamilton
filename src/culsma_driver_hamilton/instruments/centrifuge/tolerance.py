"""Publish the station's rated bucket imbalance and configurable operating fraction."""
from math import isfinite

from culsma_driver_hamilton.models import MethodPreparationError


class HamiltonCentrifugeToleranceInteractor:
    # HiG3 is rated for 100 g and HiG4 for 50 g. Until the station identifies
    # its model, use the lower family rating without claiming a verified model.
    default_policy = {'rated_imbalance_mg': 50000, 'tolerance_factor': 0.5}

    def resolve(self, settings):
        policy = settings.get('balance_policy')
        if 'sample_pair_tolerance_mg' in settings:
            if 'balance_policy' in settings:
                raise MethodPreparationError('HAM_HIG_BALANCE_POLICY_CONFLICT',
                                             'Choose the bucket mass policy or the legacy per-well policy')
            limit = settings['sample_pair_tolerance_mg']
            if type(limit) not in (int, float) or not isfinite(limit) or limit < 0:
                raise MethodPreparationError('HAM_HIG_PAIR_TOLERANCE_INVALID', 'Expected a nonnegative tolerance in mg')
            return {'sample_pair_tolerance_mg': limit}
        if 'balance_policy' not in settings:
            policy = dict(self.default_policy)
            source = 'lower_published_hig_family_rating'
        else:
            source = 'station_configuration'
        if (not isinstance(policy, dict) or set(policy) != {'rated_imbalance_mg', 'tolerance_factor'}
                or any(type(v) not in (int, float) or not isfinite(v) for v in policy.values())
                or policy['rated_imbalance_mg'] <= 0 or not 0 < policy['tolerance_factor'] <= 1):
            raise MethodPreparationError('HAM_HIG_BALANCE_POLICY_INVALID',
                                         'Require a positive rated imbalance in mg and a factor in (0, 1]')
        return {'balance_policy': dict(policy), 'balance_policy_source': source}
