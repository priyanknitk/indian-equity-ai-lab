"""Strict records shared by the offline swing decision workflow."""

import hashlib
import json
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StrictRecord(BaseModel):
    """A versioned record with no silent acceptance of misspelled fields."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Identity(StrictRecord):
    exchange: Literal["NSE"]
    segment: Literal["CM"]
    isin: NonEmpty
    series: Literal["EQ"]
    symbol: NonEmpty
    exchange_instrument_id: NonEmpty


class Snapshot(StrictRecord):
    snapshot_id: NonEmpty
    session: date
    cutoff: AwareDatetime
    calendar_version: NonEmpty
    source_hashes: tuple[Digest, ...]
    evidence_version_hashes: dict[str, Digest] = Field(default_factory=dict)
    evidence_status: Literal["complete", "incomplete"]
    rejection_reasons: tuple[NonEmpty, ...] = ()

    @field_validator("source_hashes")
    @classmethod
    def require_sources(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or len(value) != len(set(value)):
            raise ValueError("snapshot requires unique source hashes")
        return value


class Candidate(StrictRecord):
    candidate_id: NonEmpty
    snapshot_id: NonEmpty
    identity: Identity
    prior_range_high_paise: Annotated[int, Field(gt=0)]
    raw_reference_close_paise: Annotated[int, Field(gt=0)]
    adjusted_close_paise: Annotated[int, Field(gt=0)]
    trailing_adjusted_closes_paise: tuple[Annotated[int, Field(gt=0)], ...]
    breakout_score: Decimal
    trailing_turnover_inr: Annotated[int, Field(gt=0)]
    rank: Annotated[int, Field(gt=0)]
    evidence_ids: tuple[NonEmpty, ...]

    @field_validator("evidence_ids")
    @classmethod
    def require_evidence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or len(value) != len(set(value)):
            raise ValueError("candidate requires unique evidence IDs")
        return value


class Review(StrictRecord):
    decision_id: NonEmpty
    candidate_id: NonEmpty
    action: Literal["accept", "reject"]
    reason_codes: tuple[NonEmpty, ...]
    thesis: NonEmpty
    invalidation: NonEmpty
    packet_ids: tuple[NonEmpty, ...]
    reviewer_revision: NonEmpty

    @field_validator("reason_codes", "packet_ids")
    @classmethod
    def nonempty_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or len(value) != len(set(value)):
            raise ValueError("review reason codes and packet IDs must be nonempty and unique")
        return value


class Holding(StrictRecord):
    position_id: NonEmpty
    decision_id: NonEmpty
    identity: Identity
    quantity: Annotated[int, Field(gt=0)]
    entry_session: date
    due_exit_session: date
    mark_status: Literal["observed", "missing"]


class PriorDecision(StrictRecord):
    decision_id: NonEmpty
    candidate_id: NonEmpty
    review_session: date
    original_action: Literal["accept", "reject"]
    status: Literal["no_execution_evidence", "rejected_as_recorded"]
    note: NonEmpty


class Intent(StrictRecord):
    intent_id: NonEmpty
    book: NonEmpty
    decision_id: NonEmpty
    identity: Identity
    side: Literal["buy", "sell"]
    quantity: Annotated[int, Field(gt=0)]
    reason: Literal["entry", "time_exit"]
    earliest_attempt_session: date
    expires_after_session: date
    policy_hash: Digest
    risk_checks: tuple[NonEmpty, ...]


class Event(StrictRecord):
    event_id: NonEmpty
    book: NonEmpty
    sequence: Annotated[int, Field(ge=0)]
    parent_intent_id: NonEmpty
    parent_lot_id: NonEmpty | None
    effective_session: date
    observed_at: AwareDatetime
    event_type: Literal["fill", "non_fill", "settlement", "mark", "action", "exception"]
    quantity: Annotated[int, Field(ge=0)]
    raw_price_paise: Annotated[int, Field(ge=0)]
    fee_paise: Annotated[int, Field(ge=0)]
    available_cash_delta_paise: int
    unsettled_cash_delta_paise: int
    evidence_ids: tuple[NonEmpty, ...]
    modeled: bool


class RankedReview(StrictRecord):
    rank: Annotated[int, Field(gt=0)]
    review: Review
    candidate: Candidate


class DailyReport(StrictRecord):
    schema_version: Literal[1]
    run_status: Literal["DEMO_SCRIPTED", "BLOCKED"]
    decision_session: date
    next_session: date
    snapshot_id: NonEmpty
    coverage_funnel: dict[str, int]
    held_positions: tuple[Holding, ...]
    due_exits: tuple[Holding, ...]
    ranked_reviews: tuple[RankedReview, ...]
    prior_decisions: tuple[PriorDecision, ...]
    risk_vetoes: tuple[NonEmpty, ...]
    intents: tuple[Intent, ...]
    events: tuple[Event, ...]
    exceptions: tuple[NonEmpty, ...]
    next_actions: tuple[NonEmpty, ...]
    decision_hashes: dict[str, Digest]


class DemoInput(StrictRecord):
    schema_version: Literal[1]
    snapshot: Snapshot
    next_session: date
    candidates: tuple[Candidate, ...]
    reviews: tuple[Review, ...]
    holdings: tuple[Holding, ...] = ()
    prior_decisions: tuple[PriorDecision, ...] = ()


class ScanPolicy(StrictRecord):
    schema_version: Literal[1]
    series: Literal["EQ"] = "EQ"
    range_sessions: Literal[20] = 20
    minimum_turnover_inr: Annotated[int, Field(gt=0)] = 100_000_000
    maximum_shortlist: Annotated[int, Field(gt=0, le=100)] = 30


class CandidateExclusion(StrictRecord):
    canonical_identity: NonEmpty
    symbol: str = ""
    reasons: tuple[NonEmpty, ...]


class ScanResult(StrictRecord):
    schema_version: Literal[1]
    snapshot: Snapshot
    next_session: date
    policy: ScanPolicy
    candidates: tuple[Candidate, ...]
    exclusions: tuple[CandidateExclusion, ...]
    coverage_funnel: dict[str, int]
    run_status: Literal["DIAGNOSTIC_SCAN"]


class ReviewPacket(StrictRecord):
    schema_version: Literal[1]
    packet_id: NonEmpty
    snapshot_id: NonEmpty
    candidate_hash: Digest
    prompt_revision: NonEmpty
    candidate: Candidate
    facts: tuple[NonEmpty, ...]


class ModelMetadata(StrictRecord):
    provider: NonEmpty
    model_revision: NonEmpty
    prompt_revision: NonEmpty
    schema_revision: Literal[1] = 1
    decoding: NonEmpty
    data_rights: NonEmpty
    permitted_fields: tuple[NonEmpty, ...]


class ReviewBudget(StrictRecord):
    maximum_calls: Annotated[int, Field(gt=0)] = 100
    maximum_cost_usd: Decimal = Decimal("1.00")
    timeout_seconds: Annotated[int, Field(gt=0)] = 30
    maximum_retries: Annotated[int, Field(ge=0, le=1)] = 1

    @field_validator("maximum_cost_usd")
    @classmethod
    def positive_cost(cls, value: Decimal) -> Decimal:
        if value < 0:
            raise ValueError("maximum_cost_usd cannot be negative")
        return value


class ReviewFailure(StrictRecord):
    candidate_id: NonEmpty
    cache_key: Digest
    reason: NonEmpty
    attempts: Annotated[int, Field(ge=1)]
    transient: bool


class ReviewTelemetry(StrictRecord):
    candidate_id: NonEmpty
    cache_key: Digest
    cache_hit: bool
    attempts: Annotated[int, Field(ge=1)]
    latency_ms: Annotated[int, Field(ge=0)]
    estimated_cost_usd: Decimal
    input_tokens: Annotated[int, Field(ge=0)] = 0
    output_tokens: Annotated[int, Field(ge=0)] = 0


class ReviewResult(StrictRecord):
    schema_version: Literal[1]
    snapshot_id: NonEmpty
    model: ModelMetadata
    run_status: Literal["REVIEWS_VALIDATED", "DEGRADED_NO_AI_ENTRIES"]
    reviews: tuple[Review, ...]
    failures: tuple[ReviewFailure, ...]
    telemetry: tuple[ReviewTelemetry, ...]
    accepted: int
    rejected: int


def canonical_hash(record: BaseModel) -> str:
    """Hash a model's canonical JSON without paths or volatile runtime metadata."""
    payload = json.dumps(
        record.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
