import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from faultline.domain import Hypothesis
from faultline.llm.types import (
    RepairCause,
    classify_error_type,
    describe_validation_error,
)


def failure_for(payload: str) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        Hypothesis.model_validate_json(payload)
    return caught.value


VALID = (
    '"id":"h1","statement":"s","suspect_service":"cart","fault_category":"code_error",'
    '"prior_logodds":0.5'
)


@pytest.mark.parametrize(
    ("payload", "cause", "location"),
    [
        ("{not json", RepairCause.INVALID_JSON, ""),
        ("{" + VALID + ',"confidence":0.9}', RepairCause.EXTRA_FIELD, "confidence"),
        ('{"id":"h1"}', RepairCause.MISSING_FIELD, "statement"),
        ("{" + VALID.replace('0.5', '"high"') + "}", RepairCause.INVALID_TYPE, "prior_logodds"),
        ("{" + VALID.replace("code_error", "gremlins") + "}", RepairCause.INVALID_TYPE,
         "fault_category"),
        ("{" + VALID + ',"posterior":1.5}', RepairCause.CONSTRAINT, "posterior"),
        ("{" + VALID.replace('"h1"', '""') + "}", RepairCause.CONSTRAINT, "id"),
    ],
)  # fmt: skip
def test_each_cause_is_recognized(payload: str, cause: RepairCause, location: str) -> None:
    failure = describe_validation_error(failure_for(payload))
    assert cause in failure.causes
    assert location in failure.locations


def test_several_errors_give_distinct_sorted_causes() -> None:
    payload = "{" + VALID.replace("code_error", "gremlins") + ',"extra":1,"posterior":2}'
    failure = describe_validation_error(failure_for(payload))
    assert failure.causes == tuple(sorted(set(failure.causes)))
    assert set(failure.causes) == {
        RepairCause.EXTRA_FIELD,
        RepairCause.INVALID_TYPE,
        RepairCause.CONSTRAINT,
    }
    assert failure.error_count == 3


def test_nested_location_is_dotted() -> None:
    payload = "{" + VALID + ',"planned_tests":[{"hypothesis_id":"h1"}]}'
    failure = describe_validation_error(failure_for(payload))
    assert "planned_tests.0.tool" in failure.locations


@given(st.text())
def test_classification_is_total(error_type: str) -> None:
    assert classify_error_type(error_type) in RepairCause
