from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from faultline.domain import (
    Budget,
    BudgetUsage,
    CaseLabel,
    Claim,
    FaultCategory,
    Hypothesis,
    RCAReport,
    RootCauseCandidate,
    TimeWindow,
)

T0 = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
PARIS_SUMMER = timezone(timedelta(hours=2))

HYPOTHESIS: dict[str, Any] = {
    "id": "h1",
    "statement": "cart fails because redis is unreachable",
    "suspect_service": "cart",
    "fault_category": "dependency_unavailable",
    "prior_logodds": -1.2,
}
USAGE = BudgetUsage(
    llm_calls=0, tool_calls=0, input_tokens=0, output_tokens=0, cached_tokens=0, usd=0.0,
    wall_seconds=0.0,
)  # fmt: skip


def candidate(rank: int) -> RootCauseCandidate:
    return RootCauseCandidate(
        rank=rank,
        service="cart",
        fault_category=FaultCategory.CODE_ERROR,
        confidence=0.5,
        supporting_claim_ids=[],
    )


def report(**overrides: Any) -> RCAReport:
    fields: dict[str, Any] = {
        "investigation_id": "inv-1", "summary": "", "root_causes": [], "propagation_path": [],
        "timeline": [], "blast_radius": [], "claims": [], "open_questions": [], "remediation": [],
        "abstained": True, "degraded": False, "usage": USAGE, "versions": {},
    }  # fmt: skip
    return RCAReport(**(fields | overrides))


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        TimeWindow(start=datetime(2026, 9, 24, 12, 0), end=T0)  # noqa: DTZ001


def test_non_utc_offset_normalized_to_utc() -> None:
    window = TimeWindow(start=datetime(2026, 9, 24, 14, 0, tzinfo=PARIS_SUMMER), end=T0)
    assert window.start == T0
    assert window.start.tzinfo is UTC


def test_serialized_timestamps_are_iso_8601_utc() -> None:
    window = TimeWindow(start=T0, end=T0 + timedelta(minutes=5))
    assert (
        window.model_dump_json() == '{"start":"2026-09-24T12:00:00Z","end":"2026-09-24T12:05:00Z"}'
    )


def test_inverted_window_rejected() -> None:
    with pytest.raises(ValidationError, match="before its start"):
        TimeWindow(start=T0, end=T0 - timedelta(seconds=1))


def test_empty_window_allowed() -> None:
    assert TimeWindow(start=T0, end=T0).end == T0


def test_unknown_enum_rejected() -> None:
    with pytest.raises(ValidationError, match="fault_category"):
        Hypothesis.model_validate(HYPOTHESIS | {"fault_category": "gremlins"})


def test_extra_field_rejected() -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        Hypothesis.model_validate(HYPOTHESIS | {"confidence": 0.9})


@pytest.mark.parametrize("posterior", [-0.01, 1.01])
def test_posterior_out_of_range_rejected(posterior: float) -> None:
    with pytest.raises(ValidationError, match="posterior"):
        Hypothesis.model_validate(HYPOTHESIS | {"posterior": posterior})


@pytest.mark.parametrize("confidence", [-0.1, 1.5])
def test_confidence_out_of_range_rejected(confidence: float) -> None:
    with pytest.raises(ValidationError, match="confidence"):
        RootCauseCandidate.model_validate(candidate(1).model_dump() | {"confidence": confidence})


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_nan_and_infinity_rejected(value: float) -> None:
    with pytest.raises(ValidationError):
        Hypothesis.model_validate(HYPOTHESIS | {"prior_logodds": value})


def test_rank_starts_at_one() -> None:
    with pytest.raises(ValidationError, match="rank"):
        candidate(0)


def test_report_ranks_must_be_one_to_n() -> None:
    assert len(report(root_causes=[candidate(1), candidate(2)]).root_causes) == 2
    with pytest.raises(ValidationError, match=r"1\.\.n"):
        report(root_causes=[candidate(2), candidate(1)])


def test_negative_usage_rejected() -> None:
    with pytest.raises(ValidationError, match="input_tokens"):
        BudgetUsage.model_validate(USAGE.model_dump() | {"input_tokens": -1})


def test_budget_limits_must_be_positive() -> None:
    with pytest.raises(ValidationError, match="max_usd"):
        Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=1000, max_usd=0.0,
               max_wall_seconds=60.0)  # fmt: skip


def test_observation_claim_needs_evidence() -> None:
    with pytest.raises(ValidationError, match="evidence id"):
        Claim(id="c1", kind="observation", text="p99 of cart rose 12x", evidence_ids=[])
    assert Claim(id="c2", kind="inference", text="redis is the cause", evidence_ids=[])


def test_empty_id_rejected() -> None:
    with pytest.raises(ValidationError, match="id"):
        Hypothesis.model_validate(HYPOTHESIS | {"id": ""})


def test_contracts_are_immutable() -> None:
    hypothesis = Hypothesis.model_validate(HYPOTHESIS)
    with pytest.raises(ValidationError, match="frozen"):
        hypothesis.posterior = 0.9  # type: ignore[misc]
    assert hypothesis.model_copy(update={"posterior": 0.9}).posterior == 0.9


def test_case_label_revert_before_injection_rejected() -> None:
    with pytest.raises(ValidationError, match="reverted_at"):
        CaseLabel(
            case_id="c1", scenario_id="s1", family="flag", split="dev", root_causes=[],
            injected_at=T0, reverted_at=T0 - timedelta(minutes=1), change_visibility="visible",
            decoy_change_ids=[], expected_propagation=[], expected_runbook_ids=[], observable=True,
            observability_deltas={},
        )  # fmt: skip
