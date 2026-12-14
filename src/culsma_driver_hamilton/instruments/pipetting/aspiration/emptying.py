"""Station-specific settings for the final draw only. All distances are in mm."""

from culsma_driver_hamilton.models import MethodPreparationError
from .geometry import number


class EmptyingMethods:
    """Match the current channel's calibration without borrowing it from another support."""

    target = ('container_model', 'tip_model', 'liquid_class', 'support')

    def __init__(self, pipetting):
        self.methods = {}
        rows = pipetting.get('emptying_methods', [])
        if not isinstance(rows, list):
            raise MethodPreparationError('HAM_ASPIRATION_PROFILE_INVALID', 'Expected a list of emptying methods')
        for row in rows:
            try:
                self.register(row)
            except (ArithmeticError, KeyError, TypeError, ValueError) as exc:
                raise MethodPreparationError('HAM_ASPIRATION_PROFILE_INVALID', f'Invalid emptying method: {exc}') from exc

    def register(self, row):
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                for k in (*self.target, 'basis')):
            raise ValueError('Specify container, tip, liquid class, support and calibration basis')
        key = tuple(row[k] for k in self.target)
        if key in self.methods:
            raise ValueError(f'Ambiguous calibration for {key}')
        fields = {'fixed': {'height_mm'}, 'touch_off': {'contact_height_mm', 'lift_mm'}}[row['positioning']]
        if set(row) - {*self.target, 'basis', 'positioning', 'max_residual_uL'} != fields:
            raise ValueError(f'Expected {sorted(fields)} for {row["positioning"]}')
        for field in fields | ({'max_residual_uL'} & row.keys()):
            if type(row[field]) not in (int, float) or (number(row[field]) == 0 and field in ('lift_mm', 'height_mm')):
                raise ValueError(f'Invalid {field}')
        self.methods[key] = dict(row)

    def resolve(self, container_model, tip_model, liquid_class, support):
        return self.methods.get((container_model, tip_model, liquid_class, support))

    @staticmethod
    def fixed_policy(fixed, method):
        """Keep ordinary fixed positioning separate from the emptying calibration."""
        if method is None:
            return fixed
        settings = dict(fixed)
        settings.pop('contact_height_mm', None)
        if method['positioning'] == 'touch_off':
            contact = number(method['contact_height_mm'])
            settings.update(contact_height_mm=contact, height_mm=contact + number(method['lift_mm']))
        else:
            settings['height_mm'] = number(method['height_mm'])
        return settings

    @staticmethod
    def check_position(limits, height, contact, grid, residual):
        method = limits.get('emptying')
        if height == 0 and limits.get('emptying_clearance_required'):
            return ('No positive emptying clearance. Configure a measured fixed height or touch-off lift. '
                    + limits['emptying_clearance_required'])
        if contact is not None and height <= contact:
            return 'Emptying with touch-off requires a positive lift'
        if contact is not None and (height - contact) % grid:
            return 'Touch-off lift is not on the channel grid'
        if method and 'max_residual_uL' in method and residual > number(method['max_residual_uL']):
            return f'Geometric residual {residual} uL exceeds the configured emptying limit'
        return None
