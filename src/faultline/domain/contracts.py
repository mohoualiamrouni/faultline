"""Typed contracts exchanged between agents, tools, the ledger and the evals (SPEC 6.8).

Names, fields and semantics follow the SPEC skeleton. Extensions, all stricter than the skeleton:
- every timestamp is `UtcDatetime` (aware, normalized to UTC);
- every contract forbids unknown fields, rejects NaN and infinity, and is immutable (update with
  `model_copy(update=...)`), because agents exchange these objects, never free text (CLAUDE.md
  rule 3);
- ids are non-empty; probabilities lie in [0, 1]; ranks start at 1; usage counters are non-negative;
- windows end at or after their start;
- no floating claim: an observation cites evidence, an inference or a recommendation cites evidence
  or other claims (`claim_ids`, an extension), and in a report every claim reaches evidence through
  its citations;
- `Budget` holds the per-investigation limits that SPEC 6.2 names but the skeleton omits.
"""

from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from faultline.domain.time import UtcDatetime

NonEmptyStr = Annotated[str, Field(min_length=1)]
Probability = Annotated[float, Field(ge=0.0, le=1.0)]
Count = Annotated[int, Field(ge=0)]
NonNegativeFloat = Annotated[float, Field(ge=0.0)]


class Contract(BaseModel):
    """Base for every contract: strict about shape, immutable once built."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Severity(StrEnum):
    SEV1 = "sev1"
    SEV2 = "sev2"
    SEV3 = "sev3"
    SEV4 = "sev4"


class FaultCategory(StrEnum):
    CODE_ERROR = "code_error"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    NETWORK_LATENCY = "network_latency"
    PACKET_LOSS = "packet_loss"
    CPU_SATURATION = "cpu_saturation"
    MEMORY_LEAK = "memory_leak"
    PROCESS_CRASH = "process_crash"
    PROCESS_HANG = "process_hang"
    QUEUE_BACKLOG = "queue_backlog"
    TRAFFIC_SURGE = "traffic_surge"
    EXTERNAL_RATE_LIMIT = "external_rate_limit"
    BAD_OUTPUT_QUALITY = "bad_output_quality"
    UNKNOWN = "unknown"


class Strength(StrEnum):
    STRONG_SUPPORT = "strong_support"
    MODERATE_SUPPORT = "moderate_support"
    WEAK_SUPPORT = "weak_support"
    NEUTRAL = "neutral"
    WEAK_REFUTE = "weak_refute"
    MODERATE_REFUTE = "moderate_refute"
    STRONG_REFUTE = "strong_refute"


class TimeWindow(Contract):
    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _end_not_before_start(self) -> Self:
        if self.end < self.start:
            raise ValueError("window end is before its start")
        return self


class Alert(Contract):
    fingerprint: NonEmptyStr
    name: NonEmptyStr
    severity: Severity
    service: str | None
    labels: dict[str, str]
    annotations: dict[str, str]
    starts_at: UtcDatetime
    source: Literal["alertmanager", "replay", "manual"]


class QuerySpec(Contract):
    tool: NonEmptyStr
    params: dict[str, JsonValue]
    window: TimeWindow
    backend: Literal["live", "replay"]
    snapshot_id: str | None = None


class Evidence(Contract):
    id: NonEmptyStr
    investigation_id: NonEmptyStr
    agent: NonEmptyStr
    query: QuerySpec
    digest: str
    full_result_ref: NonEmptyStr
    full_result_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    created_at: UtcDatetime


class PlannedTest(Contract):
    hypothesis_id: NonEmptyStr
    tool: NonEmptyStr
    params: dict[str, JsonValue]
    expected_if_true: NonEmptyStr
    expected_if_false: NonEmptyStr


class Hypothesis(Contract):
    id: NonEmptyStr
    statement: NonEmptyStr
    suspect_service: NonEmptyStr
    fault_category: FaultCategory
    prior_logodds: float
    posterior: Probability | None = None
    status: Literal["open", "supported", "refuted", "inconclusive"] = "open"
    planned_tests: list[PlannedTest] = Field(default_factory=list)


class EvidenceAssessment(Contract):
    evidence_id: NonEmptyStr
    hypothesis_id: NonEmptyStr
    strength: Strength
    rationale: NonEmptyStr  # one or two sentences, must reference numbers in the evidence


class IncidentBrief(Contract):
    incident_id: NonEmptyStr
    alerts: list[Alert]
    window: TimeWindow
    severity: Severity
    affected_services: list[str]
    symptoms: list[str]
    prior_suspects: list[tuple[str, float]]  # (service, score) from ML priors
    similar_incident_ids: list[str]


class CritiqueDecision(Contract):
    decision: Literal["continue", "stop"]
    blocking_objections: list[str]
    coverage_gaps: list[str]
    next_tests: list[PlannedTest]


ClaimKind = Literal["observation", "inference", "recommendation"]


class Claim(Contract):
    """One statement in a report. Every claim is attached to evidence, directly or through claims.

    An observation states what the evidence shows, so it cites evidence and no other claim (a
    statement derived from claims is an inference). An inference or a recommendation cites at least
    one evidence id or one other claim id.
    """

    id: NonEmptyStr
    kind: ClaimKind
    text: NonEmptyStr
    evidence_ids: list[NonEmptyStr]
    claim_ids: list[NonEmptyStr] = Field(default_factory=list)

    @model_validator(mode="after")
    def _attached(self) -> Self:
        if self.id in self.claim_ids:
            raise ValueError(f"claim {self.id} cites itself")
        if self.kind == "observation":
            if not self.evidence_ids:
                raise ValueError("an observation claim must cite at least one evidence id")
            if self.claim_ids:
                raise ValueError(
                    "an observation cites evidence only; derived claims are inferences"
                )
        elif not (self.evidence_ids or self.claim_ids):
            raise ValueError(f"an {self.kind} claim must cite at least one evidence id or claim id")
        return self


class ClaimVerdict(Contract):
    claim_id: NonEmptyStr
    supported: bool
    reason: str


class TimelineEvent(Contract):
    ts: UtcDatetime
    kind: Literal["alert", "change", "anomaly", "log", "action", "note"]
    text: str
    evidence_ids: list[NonEmptyStr] = Field(default_factory=list)


class RemediationProposal(Contract):
    id: NonEmptyStr
    action: Literal[
        "disable_flag", "restart_service", "scale_service", "rollback_change", "escalate"
    ]
    target: NonEmptyStr
    params: dict[str, JsonValue]
    runbook_id: str | None
    risk: Literal["low", "medium", "high"]
    dry_run_plan: str
    requires_approval: bool = True


class RootCauseCandidate(Contract):
    rank: Annotated[int, Field(ge=1)]
    service: NonEmptyStr
    fault_category: FaultCategory
    confidence: Probability  # calibrated posterior
    supporting_claim_ids: list[NonEmptyStr]


class BudgetUsage(Contract):
    llm_calls: Count
    tool_calls: Count
    input_tokens: Count
    output_tokens: Count
    cached_tokens: Count
    usd: NonNegativeFloat
    wall_seconds: NonNegativeFloat


class Budget(Contract):
    """Per-investigation limits (SPEC 6.2). The gateway and tools charge usage against them.

    The limit on time is relative (`max_wall_seconds`), so one budget written in
    `config/budgets.yaml` serves every investigation. The absolute deadline is computed once, with
    `deadline(started_at)`, when the investigation starts, and the budget tracker carries it: the
    parallel specialists then share one clock instead of each starting its own.
    """

    max_llm_calls: Annotated[int, Field(gt=0)]
    max_tool_calls: Annotated[int, Field(gt=0)]
    max_tokens: Annotated[int, Field(gt=0)]
    max_usd: Annotated[float, Field(gt=0.0)]
    max_wall_seconds: Annotated[float, Field(gt=0.0)]

    def deadline(self, started_at: datetime) -> datetime:
        """Absolute deadline for an investigation that started at `started_at` (aware, UTC)."""
        if started_at.utcoffset() is None:
            raise ValueError("started_at must be timezone-aware")
        return started_at.astimezone(UTC) + timedelta(seconds=self.max_wall_seconds)


class RCAReport(Contract):
    investigation_id: NonEmptyStr
    summary: str
    root_causes: list[RootCauseCandidate]
    propagation_path: list[str]  # from root cause to the user-facing symptom
    timeline: list[TimelineEvent]
    blast_radius: list[str]
    claims: list[Claim]
    open_questions: list[str]
    remediation: list[RemediationProposal]
    abstained: bool
    degraded: bool
    usage: BudgetUsage
    versions: dict[str, str]  # prompt hashes, model ids, config hash, git sha

    @model_validator(mode="after")
    def _ranks_are_one_to_n(self) -> Self:
        ranks = [candidate.rank for candidate in self.root_causes]
        if ranks != list(range(1, len(ranks) + 1)):
            raise ValueError(f"root cause ranks must be 1..n in order, got {ranks}")
        return self

    @model_validator(mode="after")
    def _claims_resolve_and_reach_evidence(self) -> Self:
        by_id = {claim.id: claim for claim in self.claims}
        if len(by_id) != len(self.claims):
            raise ValueError("claim ids must be unique within a report")
        cited = {cid for claim in self.claims for cid in claim.claim_ids} | {
            cid for candidate in self.root_causes for cid in candidate.supporting_claim_ids
        }
        if unknown := sorted(cited - by_id.keys()):
            raise ValueError(f"cited claim ids not in the report: {unknown}")
        grounded = {claim.id for claim in self.claims if claim.evidence_ids}
        changed = True
        while changed:
            reached = {
                claim.id
                for claim in self.claims
                if claim.id not in grounded and grounded.intersection(claim.claim_ids)
            }
            grounded |= reached
            changed = bool(reached)
        if floating := sorted(by_id.keys() - grounded):
            raise ValueError(f"claims that reach no evidence through their citations: {floating}")
        return self


class GroundTruthCause(Contract):
    service: NonEmptyStr
    fault_category: FaultCategory


class CaseLabel(Contract):
    case_id: NonEmptyStr
    scenario_id: NonEmptyStr
    family: NonEmptyStr
    split: Literal[
        "examples",
        "dev",
        "test_iid",
        "test_ood_target",
        "test_ood_family",
        "nofault",
        "redteam",
        "concurrent",
    ]
    root_causes: list[GroundTruthCause]
    injected_at: UtcDatetime
    reverted_at: UtcDatetime | None
    change_visibility: Literal["visible", "hidden"]
    decoy_change_ids: list[str]
    expected_propagation: list[str]
    expected_runbook_ids: list[str]
    observable: bool
    observability_deltas: dict[str, float]

    @model_validator(mode="after")
    def _reverted_after_injected(self) -> Self:
        if self.reverted_at is not None and self.reverted_at < self.injected_at:
            raise ValueError("reverted_at is before injected_at")
        return self
