"""Long runtime policies must survive the vendor's bounded literal lexer."""
import json
import re

import pytest

from culsma_driver_hamilton.instruments.pipetting.actions import hsl_string
from culsma_driver_hamilton.simulation.interactors import HamiltonMethodDecodeInteractor
from culsma_driver_hamilton.simulation.models import SimulationError


@pytest.mark.parametrize('value', ['', 'water', 'a' * 250, 'a' * 251,
                                    ('\\"+,' * 8000)])
def test_long_and_escaped_values_round_trip_without_truncation(value):
    expression = hsl_string(value)
    literals = re.findall(r'"(?:\\.|[^"\\])*"', expression)
    assert all(len(part) <= 502 for part in literals)
    assert ''.join(json.loads(part) for part in literals) == value
    decoder = HamiltonMethodDecodeInteractor()
    assert decoder.arguments(decoder.compact(expression) + ',5') == [('string', value), ('number', 5)]


@pytest.mark.parametrize('expression', ['"a"+variable', '"a"+5', '"a"+'])
def test_decoder_only_accepts_literal_concatenation(expression):
    with pytest.raises(SimulationError):
        HamiltonMethodDecodeInteractor().arguments(expression)
