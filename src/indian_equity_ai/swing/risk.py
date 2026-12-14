"""Pure portfolio sizing and risk constraints for accepted swing candidates."""

from collections.abc import Sequence
from datetime import date
from decimal import ROUND_FLOOR, Decimal

from indian_equity_ai.swing.contracts import (
    BookState,
    Intent,
    Review,
    RiskCandidate,
    RiskPolicy,
    canonical_hash,
)


class RiskError(RuntimeError):
    """Raised when risk inputs cannot support a deterministic decision."""


def policy_hash(policy: RiskPolicy) -> str:
    return canonical_hash(policy)


def verified_nav_paise(state: BookState) -> int:
    missing = []
    holdings = 0
    for position in state.positions:
        mark = state.marks.get(position.identity.isin)
        if mark is None:
            missing.append(position.identity.isin)
            continue
        holdings += position.quantity * mark
    if missing:
        raise RiskError(f"Cannot risk new entries with missing marks: {sorted(missing)}")
    unsettled = sum(row.amount_paise for row in state.receivables)
    return state.available_cash_paise + unsettled + holdings


def propose_entry_intents(
    state: BookState,
    candidates: Sequence[RiskCandidate],
    reviews: Sequence[Review],
    policy: RiskPolicy,
    earliest_attempt_session: date,
) -> tuple[tuple[Intent, ...], tuple[str, ...]]:
    """Allocate accepted rank-ordered candidates without pyramiding or borrowing."""
    if state.policy_hash != policy_hash(policy):
        raise RiskError("Book policy hash does not match the requested risk policy")
    review_by_id = {review.candidate_id: review for review in reviews}
    if len(review_by_id) != len(reviews):
        raise RiskError("Duplicate AI reviews cannot be risked")
    expected = {row.candidate.candidate_id for row in candidates}
    if set(review_by_id) != expected:
        raise RiskError("Risk reviews must match the supplied candidate IDs exactly")
    nav = verified_nav_paise(state)
    if nav <= 0:
        raise RiskError("Verified NAV must be positive")
    max_position_cost = int(
        (Decimal(nav) * policy.new_position_nav_fraction).to_integral_value(
            rounding=ROUND_FLOOR
        )
    )
    held = {position.identity.isin for position in state.positions}
    slots = policy.maximum_positions - len(state.positions)
    available = state.available_cash_paise
    intents = []
    vetoes = []
    ranked = sorted(
        candidates,
        key=lambda row: (row.candidate.rank, row.candidate.identity.isin),
    )
    for risk_candidate in ranked:
        candidate = risk_candidate.candidate
        review = review_by_id[candidate.candidate_id]
        if review.action != "accept":
            vetoes.append(f"{review.decision_id}:ai_reject")
            continue
        if candidate.identity.isin in held:
            vetoes.append(f"{review.decision_id}:already_held")
            continue
        if slots <= 0:
            vetoes.append(f"{review.decision_id}:position_limit")
            continue
        budget = min(max_position_cost, available - policy.fee_reserve_paise)
        if budget < risk_candidate.decision_close_paise + policy.fee_reserve_paise:
            vetoes.append(f"{review.decision_id}:insufficient_settled_cash")
            continue
        unrounded = budget // risk_candidate.decision_close_paise
        quantity = unrounded - (unrounded % risk_candidate.lot_size)
        if quantity <= 0:
            vetoes.append(f"{review.decision_id}:invalid_lot_at_budget")
            continue
        reserve = quantity * risk_candidate.decision_close_paise + policy.fee_reserve_paise
        intent = Intent(
            intent_id=f"intent-{review.decision_id}-entry",
            book=state.book,
            decision_id=review.decision_id,
            identity=candidate.identity,
            side="buy",
            quantity=quantity,
            reason="entry",
            earliest_attempt_session=earliest_attempt_session,
            expires_after_session=earliest_attempt_session,
            policy_hash=state.policy_hash,
            risk_checks=(
                "exact_identity",
                "settled_cash_only",
                "no_pyramiding",
                "position_limit",
                "nav_slot_cap",
                "whole_lot",
            ),
        )
        intents.append(intent)
        held.add(candidate.identity.isin)
        slots -= 1
        available -= reserve
    return tuple(intents), tuple(vetoes)
