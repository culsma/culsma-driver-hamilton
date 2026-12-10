"""Export validates source membership after action-module lowering."""
from dataclasses import replace

import pytest

from culsma_driver_hamilton.instruments.pipetting.compilation_artifacts import (
    expected_source_actions, validate_compilation_result,
)
from culsma_driver_hamilton.models import MethodPreparationError
from test_continuous_mixing import compile_mix


@pytest.mark.parametrize('count', [1, 5, 100])
def test_lowered_actions_keep_every_source_cycle_valid_through_export(count):
    result = compile_mix(count)
    expected = expected_source_actions(result)
    assert [(p.step_id, stroke.action_id, call[0]) for p, stroke, call, _ in expected] == [
        (m.step_id, m.stroke_id, m.native_action) for m in result.source_mapping]
    validate_compilation_result(result)


@pytest.mark.parametrize('fault', ['missing', 'duplicate', 'order', 'identity', 'purpose', 'line'])
def test_lowered_mapping_corruption_is_still_rejected(fault):
    result = compile_mix()
    rows = list(result.source_mapping)
    if fault == 'missing':
        rows.pop(2)
    elif fault == 'duplicate':
        rows.insert(2, rows[2])
    elif fault == 'order':
        rows[1], rows[2] = rows[2], rows[1]
    elif fault == 'identity':
        rows[1] = replace(rows[1], step_id='unrelated')
    elif fault == 'purpose':
        rows[1] = replace(rows[1], purpose='')
    else:
        rows[1] = replace(rows[1], hsl_line=1)
    with pytest.raises(MethodPreparationError) as error:
        validate_compilation_result(replace(result, source_mapping=tuple(rows)))
    assert error.value.code == 'HAM_SOURCE_MAPPING_INVALID'


@pytest.mark.parametrize('fault', ['unknown', 'duplicate', 'aliquot', 'span'])
def test_lowering_cannot_claim_invalid_source_members(fault):
    result = compile_mix()
    fragment = result.fragments[0]
    action = next(a for a in fragment.actions if a.source_members)
    members = list(action.source_members)
    step, span, stroke, aliquot = members[0]
    if fault == 'unknown':
        members[0] = ('unknown', span, stroke, aliquot)
    elif fault == 'duplicate':
        members.append(members[0])
    elif fault == 'aliquot':
        members[0] = (step, span, stroke, aliquot + 1)
    else:
        members[0] = (step, object(), stroke, aliquot)
    changed = replace(action, source_members=tuple(members))
    fragment = replace(fragment, actions=tuple(changed if a is action else a for a in fragment.actions))
    with pytest.raises(MethodPreparationError) as error:
        expected_source_actions(replace(result, fragments=(fragment, *result.fragments[1:])))
    assert error.value.code == 'HAM_SOURCE_MAPPING_INVALID'
