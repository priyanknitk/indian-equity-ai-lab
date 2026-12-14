"""Strict records shared by the offline swing decision workflow."""

import hashlib
import json
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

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


class RiskPolicy(StrictRecord):
    schema_version: Literal[1]
    initial_cash_paise: Annotated[int, Field(gt=0)] = 100_000_000
    maximum_positions: Annotated[int, Field(gt=0)] = 10
    new_position_nav_fraction: Decimal = Decimal("0.10")
    holding_sessions: Annotated[int, Field(gt=0)] = 5
    settlement_sessions: Annotated[int, Field(gt=0)] = 1
    adverse_entry_slippage_bps: Annotated[int, Field(ge=0)] = 0
    adverse_exit_slippage_bps: Annotated[int, Field(ge=0)] = 0
    fee_reserve_paise: Annotated[int, Field(ge=0)] = 0

    @field_validator("new_position_nav_fraction")
    @classmethod
    def valid_nav_fraction(cls, value: Decimal) -> Decimal:
        if not 0 < value <= 1:
            raise ValueError("new position NAV fraction must be in (0, 1]")
        return value


class RiskCandidate(StrictRecord):
    candidate: Candidate
    decision_id: NonEmpty
    decision_close_paise: Annotated[int, Field(gt=0)]
    lot_size: Annotated[int, Field(gt=0)]


class OpenQuote(StrictRecord):
    identity: Identity
    observed_at: AwareDatetime
    session: date
    raw_open_paise: Annotated[int, Field(gt=0)]
    available_quantity: Annotated[int, Field(ge=0)]
    lot_size: Annotated[int, Field(gt=0)]
    tick_paise: Annotated[int, Field(gt=0)]
    entry_fee_paise: Annotated[int, Field(ge=0)]
    exit_fee_paise: Annotated[int, Field(ge=0)]
    tradability_status: Literal[
        "verified", "restricted", "unknown", "modeled_small_trader"
    ]
    opening_capacity_status: Literal[
        "verified", "unknown", "modeled_small_trader"
    ]
    evidence_ids: tuple[NonEmpty, ...]

    @model_validator(mode="after")
    def valid_market_quote(self):
        if self.raw_open_paise % self.tick_paise:
            raise ValueError("raw open must be aligned to the supplied tick")
        if (
            self.tradability_status in {"verified", "modeled_small_trader"}
            or self.opening_capacity_status in {"verified", "modeled_small_trader"}
        ) and not self.evidence_ids:
            raise ValueError("verified open evidence requires evidence IDs")
        return self


class PositionLot(StrictRecord):
    lot_id: NonEmpty
    decision_id: NonEmpty
    identity: Identity
    quantity: Annotated[int, Field(gt=0)]
    entry_session: date
    due_session: date
    cost_basis_paise: Annotated[int, Field(gt=0)]
    policy_hash: Digest
    entry_event_id: NonEmpty


class Receivable(StrictRecord):
    receivable_id: NonEmpty
    identity: Identity
    amount_paise: Annotated[int, Field(gt=0)]
    settle_session: date
    source_event_id: NonEmpty


class BookState(StrictRecord):
    schema_version: Literal[1]
    book: NonEmpty
    policy_hash: Digest
    session: date | None
    available_cash_paise: Annotated[int, Field(ge=0)]
    receivables: tuple[Receivable, ...] = ()
    positions: tuple[PositionLot, ...] = ()
    marks: dict[str, Annotated[int, Field(gt=0)]] = Field(default_factory=dict)
    event_ids: tuple[NonEmpty, ...] = ()
    last_event_sequence: Annotated[int, Field(ge=0)] = 0


class LedgerEvent(StrictRecord):
    event: Event
    resulting_available_cash_paise: Annotated[int, Field(ge=0)]
    resulting_unsettled_cash_paise: Annotated[int, Field(ge=0)]
    resulting_quantity: Annotated[int, Field(ge=0)]
    disposition: Literal["filled", "not_filled", "pending", "applied", "blocked"]


class SessionTransition(StrictRecord):
    state: BookState
    events: tuple[LedgerEvent, ...]
    blockers: tuple[NonEmpty, ...]
    nav_paise: int | None


class ReplaySession(StrictRecord):
    session: date
    next_session: date
    next_entry_exit_session: date
    candidates: tuple[RiskCandidate, ...]
    ai_reviews: tuple[Review, ...]
    quotes: tuple[OpenQuote, ...]
    marks: dict[str, Annotated[int, Field(gt=0)]] = Field(default_factory=dict)
    splits: dict[str, tuple[int, int]] = Field(default_factory=dict)


class ReplayFixture(StrictRecord):
    schema_version: Literal[1]
    protocol_id: NonEmpty
    policy: RiskPolicy
    sessions: tuple[ReplaySession, ...]


class BookReplay(StrictRecord):
    book: Literal["baseline", "ai", "matched_ai"]
    initial_state: BookState
    final_state: BookState
    transitions: tuple[SessionTransition, ...]
    decision_intents: dict[str, tuple[Intent, ...]]
    risk_vetoes: dict[str, tuple[NonEmpty, ...]]


class ReplayResult(StrictRecord):
    schema_version: Literal[1]
    protocol_id: NonEmpty
    policy: RiskPolicy
    sessions: tuple[date, ...]
    baseline: BookReplay
    ai: BookReplay
    matched_ai: BookReplay
    previous_state_hash: Digest | None = None
    state_hashes: dict[str, Digest]
    run_status: Literal["REPLAY_COMPLETE"]


class EvaluationProtocol(StrictRecord):
    schema_version: Literal[1]
    protocol_id: NonEmpty
    starts_on: date
    ends_on: date
    minimum_sessions: Annotated[int, Field(gt=1)] = 20
    minimum_distinct_decisions: Annotated[int, Field(ge=1)] = 5
    minimum_closed_trades: Annotated[int, Field(ge=1)] = 5
    block_size: Annotated[int, Field(gt=0)] = 20
    bootstrap_draws: Annotated[int, Field(gt=0)] = 5_000
    random_seed: Annotated[int, Field(ge=0)] = 20251214
    maximum_drawdown: Decimal = Decimal("0.20")
    adverse_cost_bps: Annotated[int, Field(ge=0)] = 50
    require_complete_liquidation: bool = True
    frozen_replay_chain: Digest

    @model_validator(mode="after")
    def valid_protocol(self):
        if self.starts_on > self.ends_on:
            raise ValueError("evaluation start must not follow end")
        if self.block_size > self.minimum_sessions:
            raise ValueError("bootstrap block size cannot exceed the minimum sample")
        if not 0 < self.maximum_drawdown <= 1:
            raise ValueError("maximum drawdown must be in (0, 1]")
        return self


class PairedReturn(StrictRecord):
    session: date
    baseline_return: Decimal
    ai_gross_return: Decimal
    ai_model_cost_return: Decimal
    ai_net_return: Decimal
    difference: Decimal
    baseline_exposure: Decimal
    ai_exposure: Decimal


class BootstrapSummary(StrictRecord):
    method: Literal["paired_moving_block"]
    seed: int
    block_size: int
    draws: int
    point_estimate: Decimal
    lower_95: Decimal
    upper_95: Decimal


class BookMetrics(StrictRecord):
    book: Literal["baseline", "ai", "matched_ai"]
    compounded_return: Decimal | None
    maximum_drawdown: Decimal | None
    exposure_mean: Decimal | None
    trade_count: int
    terminal_nav_paise: int | None


class EvaluationResult(StrictRecord):
    schema_version: Literal[1]
    protocol: EvaluationProtocol
    protocol_hash: Digest
    replay_chain: Digest
    status: Literal[
        "NOT_ESTIMABLE",
        "INCONCLUSIVE",
        "POSITIVE_RESULT",
        "NEGATIVE_RESULT",
    ]
    blocking_reasons: tuple[NonEmpty, ...]
    paired_returns: tuple[PairedReturn, ...]
    bootstrap: BootstrapSummary | None
    baseline: BookMetrics
    ai: BookMetrics
    matched_ai: BookMetrics | None = None
    mean_daily_difference: Decimal | None
    adverse_cost_difference: Decimal | None
    random_veto_difference: Decimal | None
    matched_mean_daily_difference: Decimal | None = None
    direct_veto_trade_difference_paise: int | None = None
    acceptance_rate: Decimal
    promotion_eligible: bool


class PaperApproval(StrictRecord):
    schema_version: Literal[1]
    approval_id: NonEmpty
    approved_by: NonEmpty
    approved_on: date
    mode: Literal["paper"]
    protocol_hash: Digest
    evaluation_hash: Digest
    replay_chain: Digest
    manual_entry_pause_required: bool = True
    expires_on: date | None = None

    @model_validator(mode="after")
    def valid_expiry(self):
        if self.expires_on is not None and self.expires_on < self.approved_on:
            raise ValueError("paper approval cannot expire before approval")
        return self


class PaperRun(StrictRecord):
    schema_version: Literal[1]
    approval_id: NonEmpty
    as_of: date
    mode: Literal["paper"]
    replay: ReplayResult
    evaluation_hash: Digest
    protocol_hash: Digest
    previous_paper_chain: Digest | None
    paper_chain: Digest
    last_complete_session: date
    outstanding_exit_count: int
    model_spend_usd: Decimal
    run_status: Literal["PAPER_COMPLETE", "PAPER_PAUSED"]
    exceptions: tuple[NonEmpty, ...] = ()


def canonical_hash(record: BaseModel) -> str:
    """Hash a model's canonical JSON without paths or volatile runtime metadata."""
    payload = json.dumps(
        record.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
