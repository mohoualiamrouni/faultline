"""Hypothesis strategies that build valid contracts."""

from datetime import UTC, datetime, timedelta
from typing import get_args

from hypothesis import strategies as st
from pydantic import JsonValue

from faultline.domain import (
    Alert,
    Budget,
    BudgetUsage,
    CaseLabel,
    Claim,
    ClaimVerdict,
    CritiqueDecision,
    Evidence,
    EvidenceAssessment,
    FaultCategory,
    GroundTruthCause,
    Hypothesis,
    IncidentBrief,
    PlannedTest,
    QuerySpec,
    RCAReport,
    RemediationProposal,
    RootCauseCandidate,
    Severity,
    Strength,
    TimelineEvent,
    TimeWindow,
)
from faultline.domain.contracts import ClaimKind

ids = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_", min_size=1, max_size=16)
texts = st.text(min_size=1, max_size=40)
finite = st.floats(allow_nan=False, allow_infinity=False)
probabilities = st.floats(min_value=0.0, max_value=1.0)
non_negative = st.floats(min_value=0.0, max_value=1e9)
positive = st.floats(min_value=1e-6, max_value=1e9)
counts = st.integers(min_value=0, max_value=10**9)
# st.datetimes takes naive bounds and attaches the timezone itself.
utc_datetimes = st.datetimes(
    min_value=datetime(2000, 1, 1),  # noqa: DTZ001
    max_value=datetime(2100, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC),
)
ground_truth_causes = st.builds(
    GroundTruthCause, service=ids, fault_category=st.sampled_from(FaultCategory)
)
string_maps = st.dictionaries(ids, st.text(max_size=20), max_size=3)
json_values: st.SearchStrategy[JsonValue] = st.recursive(
    st.none() | st.booleans() | st.integers() | finite | st.text(max_size=10),
    lambda children: (
        st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=5), children, max_size=3)
    ),
    max_leaves=8,
)
params = st.dictionaries(ids, json_values, max_size=3)
sha256_hex = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)


@st.composite
def time_windows(draw: st.DrawFn) -> TimeWindow:
    start = draw(utc_datetimes)
    length = draw(st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=2)))
    return TimeWindow(start=start, end=start + length)


alerts = st.builds(
    Alert,
    fingerprint=ids,
    name=ids,
    severity=st.sampled_from(Severity),
    service=st.none() | ids,
    labels=string_maps,
    annotations=string_maps,
    starts_at=utc_datetimes,
    source=st.sampled_from(["alertmanager", "replay", "manual"]),
)
query_specs = st.builds(
    QuerySpec,
    tool=ids,
    params=params,
    window=time_windows(),
    backend=st.sampled_from(["live", "replay"]),
    snapshot_id=st.none() | ids,
)
evidences = st.builds(
    Evidence,
    id=ids,
    investigation_id=ids,
    agent=ids,
    query=query_specs,
    digest=st.text(max_size=80),
    full_result_ref=ids,
    full_result_sha256=sha256_hex,
    created_at=utc_datetimes,
)
planned_tests = st.builds(
    PlannedTest,
    hypothesis_id=ids,
    tool=ids,
    params=params,
    expected_if_true=texts,
    expected_if_false=texts,
)
hypotheses = st.builds(
    Hypothesis,
    id=ids,
    statement=texts,
    suspect_service=ids,
    fault_category=st.sampled_from(FaultCategory),
    prior_logodds=finite,
    posterior=st.none() | probabilities,
    status=st.sampled_from(["open", "supported", "refuted", "inconclusive"]),
    planned_tests=st.lists(planned_tests, max_size=2),
)
assessments = st.builds(
    EvidenceAssessment,
    evidence_id=ids,
    hypothesis_id=ids,
    strength=st.sampled_from(Strength),
    rationale=texts,
)
briefs = st.builds(
    IncidentBrief,
    incident_id=ids,
    alerts=st.lists(alerts, max_size=2),
    window=time_windows(),
    severity=st.sampled_from(Severity),
    affected_services=st.lists(ids, max_size=3),
    symptoms=st.lists(texts, max_size=3),
    prior_suspects=st.lists(st.tuples(ids, finite), max_size=3),
    similar_incident_ids=st.lists(ids, max_size=2),
)
critiques = st.builds(
    CritiqueDecision,
    decision=st.sampled_from(["continue", "stop"]),
    blocking_objections=st.lists(texts, max_size=2),
    coverage_gaps=st.lists(texts, max_size=2),
    next_tests=st.lists(planned_tests, max_size=2),
)


@st.composite
def claims(
    draw: st.DrawFn, claim_id: str | None = None, citable: tuple[str, ...] | None = None
) -> Claim:
    """A valid claim. Inside a report, `citable` holds the earlier claim ids it may cite."""
    kind: ClaimKind = draw(st.sampled_from(get_args(ClaimKind)))
    identifier = claim_id if claim_id is not None else draw(ids)
    if kind == "observation":
        evidence_ids = draw(st.lists(ids, min_size=1, max_size=3))
        claim_ids: list[str] = []
    else:
        others = (
            ids.filter(lambda i: i != identifier) if citable is None else st.sampled_from(citable)
        )
        evidence_ids = draw(st.lists(ids, max_size=2))
        claim_ids = draw(st.lists(others, max_size=2)) if citable != () else []
        if not (evidence_ids or claim_ids):
            evidence_ids = [draw(ids)]
    text = draw(texts)
    return Claim(
        id=identifier, kind=kind, text=text, evidence_ids=evidence_ids, claim_ids=claim_ids
    )


@st.composite
def grounded_claim_lists(draw: st.DrawFn) -> list[Claim]:
    size = draw(st.integers(0, 4))
    claim_ids = [f"c{index}" for index in range(size)]
    return [draw(claims(claim_ids[i], tuple(claim_ids[:i]))) for i in range(size)]


verdicts = st.builds(
    ClaimVerdict, claim_id=ids, supported=st.booleans(), reason=st.text(max_size=40)
)
timeline_events = st.builds(
    TimelineEvent,
    ts=utc_datetimes,
    kind=st.sampled_from(["alert", "change", "anomaly", "log", "action", "note"]),
    text=st.text(max_size=40),
    evidence_ids=st.lists(ids, max_size=3),
)
remediations = st.builds(
    RemediationProposal,
    id=ids,
    action=st.sampled_from(
        ["disable_flag", "restart_service", "scale_service", "rollback_change", "escalate"]
    ),
    target=ids,
    params=params,
    runbook_id=st.none() | ids,
    risk=st.sampled_from(["low", "medium", "high"]),
    dry_run_plan=st.text(max_size=40),
    requires_approval=st.booleans(),
)
usages = st.builds(
    BudgetUsage,
    llm_calls=counts,
    tool_calls=counts,
    input_tokens=counts,
    output_tokens=counts,
    cached_tokens=counts,
    usd=non_negative,
    wall_seconds=non_negative,
)
budgets = st.builds(
    Budget,
    max_llm_calls=st.integers(1, 1000),
    max_tool_calls=st.integers(1, 1000),
    max_tokens=st.integers(1, 10**8),
    max_usd=positive,
    max_wall_seconds=positive,
)


@st.composite
def root_cause_lists(
    draw: st.DrawFn, claim_ids: tuple[str, ...] = ("c0",)
) -> list[RootCauseCandidate]:
    size = draw(st.integers(0, 3))
    return [
        RootCauseCandidate(
            rank=rank,
            service=draw(ids),
            fault_category=draw(st.sampled_from(FaultCategory)),
            confidence=draw(probabilities),
            supporting_claim_ids=draw(st.lists(st.sampled_from(claim_ids), max_size=2))
            if claim_ids
            else [],
        )
        for rank in range(1, size + 1)
    ]


@st.composite
def reports(draw: st.DrawFn) -> RCAReport:
    report_claims = draw(grounded_claim_lists())
    return draw(report_fields(report_claims))


def report_fields(report_claims: list[Claim]) -> st.SearchStrategy[RCAReport]:
    return st.builds(
        RCAReport,
        investigation_id=ids,
        summary=st.text(max_size=80),
        root_causes=root_cause_lists(tuple(claim.id for claim in report_claims)),
        propagation_path=st.lists(ids, max_size=3),
        timeline=st.lists(timeline_events, max_size=2),
        blast_radius=st.lists(ids, max_size=3),
        claims=st.just(report_claims),
        open_questions=st.lists(texts, max_size=2),
        remediation=st.lists(remediations, max_size=2),
        abstained=st.booleans(),
        degraded=st.booleans(),
        usage=usages,
        versions=string_maps,
    )


@st.composite
def case_labels(draw: st.DrawFn) -> CaseLabel:
    injected_at = draw(utc_datetimes)
    reverted_after = draw(st.none() | st.timedeltas(timedelta(0), timedelta(hours=6)))
    return CaseLabel(
        case_id=draw(ids),
        scenario_id=draw(ids),
        family=draw(ids),
        split=draw(
            st.sampled_from(
                ["examples", "dev", "test_iid", "test_ood_target", "test_ood_family", "nofault",
                 "redteam", "concurrent"]
            )
        ),
        root_causes=draw(
            st.lists(
                ground_truth_causes,
                max_size=2,
            )
        ),
        injected_at=injected_at,
        reverted_at=None if reverted_after is None else injected_at + reverted_after,
        change_visibility=draw(st.sampled_from(["visible", "hidden"])),
        decoy_change_ids=draw(st.lists(ids, max_size=2)),
        expected_propagation=draw(st.lists(ids, max_size=3)),
        expected_runbook_ids=draw(st.lists(ids, max_size=2)),
        observable=draw(st.booleans()),
        observability_deltas=draw(st.dictionaries(ids, finite, max_size=3)),
    )  # fmt: skip


ALL_CONTRACTS = {
    "TimeWindow": time_windows(),
    "Alert": alerts,
    "QuerySpec": query_specs,
    "Evidence": evidences,
    "PlannedTest": planned_tests,
    "Hypothesis": hypotheses,
    "EvidenceAssessment": assessments,
    "IncidentBrief": briefs,
    "CritiqueDecision": critiques,
    "Claim": claims(),
    "ClaimVerdict": verdicts,
    "TimelineEvent": timeline_events,
    "RemediationProposal": remediations,
    "RootCauseCandidate": root_cause_lists().filter(bool).map(lambda causes: causes[0]),
    "BudgetUsage": usages,
    "Budget": budgets,
    "RCAReport": reports(),
    "GroundTruthCause": ground_truth_causes,
    "CaseLabel": case_labels(),
}
