"""Absolute VANTAGE tip traversal requirements and observed DA/DD request fields."""
from dataclasses import dataclass
from decimal import Decimal
import re

from .models import MethodPreparationError


@dataclass(frozen=True)
class PipetteTraverse:
    begin_min_tip_z_mm: float
    end_min_tip_z_mm: float

    @classmethod
    def from_json(cls, row):
        fields = ('begin_min_tip_z_mm', 'end_min_tip_z_mm')
        if not isinstance(row, dict) or set(row) != set(fields):
            raise MethodPreparationError('HAM_TRAVERSE_INVALID', 'Expected both absolute tip heights in mm')
        for key in fields:
            value = row[key]
            # Four wire digits in tenths of a millimetre. This is a format bound,
            # not a statement about the travel available to an installed tool.
            if type(value) not in (int, float) or not 0 <= value <= 999.9 or Decimal(str(value)) * 10 % 1:
                raise MethodPreparationError('HAM_TRAVERSE_INVALID', f'{key} must be representable in 0.1 mm')
        return cls(*(row[key] for key in fields))


def request_traverse(lines, command, request_id):
    """Read one outgoing request in a selected run interval, ignoring its reply."""
    if command not in ('DA', 'DD') or type(request_id) is not int or not 0 <= request_id <= 9999:
        raise ValueError('Expected DA or DD and a four-digit request ID')
    action_field = 'at' if command == 'DA' else 'dm'
    prefix = re.compile(rf'A1PM{command}id0*{request_id}{action_field}[0-9]')
    matches = [line[match.start():].strip() for line in lines if (match := prefix.search(line))]
    if len(matches) != 1:
        raise ValueError(f'Expected one outgoing {command} request {request_id}, found {len(matches)}')
    heights = []
    for field in ('th', 'te'):
        tokens = [token for token in matches[0].split('&') if token.startswith(field)]
        if len(tokens) != 1 or not re.fullmatch(field + r'[0-9]{4}', tokens[0]):
            raise ValueError(f'Missing, malformed or repeated {field} in {command} request {request_id}')
        heights.append(int(tokens[0][2:]) / 10)
    return PipetteTraverse(*heights)
