"""Deterministic multi-session orchestration over pure swing transitions."""

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from indian_equity_ai.swing.contracts import (
    BookReplay,
    Intent,
    ReplayFixture,
    ReplayResult,
    ReplaySession,
    Review,
    SessionTransition,
    canonical_hash,
)
from indian_equity_ai.swing.ledger import initial_book, process_open
from indian_equity_ai.swing.risk import propose_entry_intents


class ReplayError(RuntimeError):
    """Raised when replay inputs cannot form a deterministic hash chain."""


def load_replay_fixture(path: Path) -> ReplayFixture:
    try:
        return ReplayFixture.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError) as exc:
        raise ReplayError(f"Cannot load swing replay fixture {path}: {exc}") from exc


def _accept_all(reviews: Sequence[Review]) -> tuple[Review, ...]:
    return tuple(review.model_copy(update={"action": "accept"}) for review in reviews)


def _validate_sessions(fixture: ReplayFixture) -> None:
    if not fixture.sessions:
        raise ReplayError("Replay requires at least one session")
    for previous, current in zip(fixture.sessions, fixture.sessions[1:]):
        if previous.next_session != current.session:
            raise ReplayError(
                f"Skipped session chain: {previous.session} -> {current.session}"
            )
    for session in fixture.sessions:
        if session.next_session <= session.session:
            raise ReplayError("Replay next session must follow the decision session")
        if session.next_entry_exit_session <= session.next_session:
            raise ReplayError("Entry due session must follow the next open")
        expected = {row.candidate.candidate_id for row in session.candidates}
        actual = {review.candidate_id for review in session.ai_reviews}
        if expected != actual or len(actual) != len(session.ai_reviews):
            raise ReplayError("Replay AI reviews must match candidates exactly")
        quote_by_isin = {quote.identity.isin: quote for quote in session.quotes}
        if len(quote_by_isin) != len(session.quotes):
            raise ReplayError(f"Duplicate open quotes on {session.session}")
        if any(quote.session != session.session for quote in session.quotes):
            raise ReplayError(f"Quote session mismatch on {session.session}")


def _review_accept_all(session: ReplaySession) -> tuple[Review, ...]:
    if not session.candidates:
        return ()
    return _accept_all(session.ai_reviews)


def _process_book(
    book_name: str,
    fixture: ReplayFixture,
    review_selector: Callable[[ReplaySession], tuple[Review, ...]],
) -> BookReplay:
    state = initial_book(book_name, fixture.policy)
    initial_state = state
    pending: tuple[Intent, ...] = ()
    pending_due: dict[str, date] = {}
    transitions: list[SessionTransition] = []
    decisions: dict[str, tuple[Intent, ...]] = {}
    vetoes: dict[str, tuple[str, ...]] = {}
    sessions_by_day = {
        session.session: index for index, session in enumerate(fixture.sessions)
    }

    for index, session in enumerate(fixture.sessions):
        quote_map = {quote.identity.isin: quote for quote in session.quotes}
        due_map = pending_due
        transition = process_open(
            state,
            session.session,
            fixture.policy,
            pending,
            quote_map,
            session.marks,
            next_session=session.next_session,
            entry_due_sessions=due_map,
            splits=session.splits,
        )
        transitions.append(transition)
        state = transition.state
        reviews = review_selector(session)
        intents, rejected = propose_entry_intents(
            state,
            session.candidates,
            reviews,
            fixture.policy,
            session.next_session,
        )
        decision_key = session.session.isoformat()
        decisions[decision_key] = intents
        vetoes[decision_key] = rejected
        if index + 1 == len(fixture.sessions):
            pending = ()
        elif session.next_session not in sessions_by_day:
            raise ReplayError(f"Next replay session is absent: {session.next_session}")
        else:
            pending = intents
            pending_due = {
                intent.intent_id: session.next_entry_exit_session for intent in intents
            }

    return BookReplay(
        book=book_name,
        initial_state=initial_state,
        final_state=state,
        transitions=tuple(transitions),
        decision_intents=decisions,
        risk_vetoes=vetoes,
    )


def _process_matched_ai(
    fixture: ReplayFixture, baseline: BookReplay
) -> BookReplay:
    """Mirror baseline executable intents, removing only AI-rejected decisions."""
    state = initial_book("matched_ai", fixture.policy)
    initial_state = state
    pending: tuple[Intent, ...] = ()
    pending_due: dict[str, date] = {}
    transitions: list[SessionTransition] = []
    decisions: dict[str, tuple[Intent, ...]] = {}
    vetoes: dict[str, tuple[str, ...]] = {}
    sessions_by_day = set(fixture.sessions and [row.session for row in fixture.sessions])

    for index, session in enumerate(fixture.sessions):
        quote_map = {quote.identity.isin: quote for quote in session.quotes}
        transition = process_open(
            state,
            session.session,
            fixture.policy,
            pending,
            quote_map,
            session.marks,
            next_session=session.next_session,
            entry_due_sessions=pending_due,
            splits=session.splits,
        )
        transitions.append(transition)
        state = transition.state
        key = session.session.isoformat()
        baseline_intents = baseline.decision_intents.get(key, ())
        rejected = {
            review.decision_id
            for review in session.ai_reviews
            if review.action == "reject"
        }
        retained = tuple(
            intent.model_copy(update={
                "intent_id": intent.intent_id.replace(
                    "-entry", "-matched-entry"
                ),
                "book": "matched_ai",
            })
            for intent in baseline_intents
            if intent.decision_id not in rejected
        )
        decisions[key] = retained
        vetoes[key] = tuple(
            f"{intent.decision_id}:ai_reject"
            for intent in baseline_intents
            if intent.decision_id in rejected
        )
        if index + 1 == len(fixture.sessions):
            pending = ()
        elif session.next_session not in sessions_by_day:
            raise ReplayError(f"Next replay session is absent: {session.next_session}")
        else:
            pending = retained
            pending_due = {
                intent.intent_id: session.next_entry_exit_session for intent in retained
            }
    return BookReplay(
        book="matched_ai",
        initial_state=initial_state,
        final_state=state,
        transitions=tuple(transitions),
        decision_intents=decisions,
        risk_vetoes=vetoes,
    )


def replay_fixture(fixture: ReplayFixture) -> ReplayResult:
    """Run baseline and AI books against the same immutable fixture."""
    _validate_sessions(fixture)
    baseline = _process_book("baseline", fixture, _review_accept_all)
    ai = _process_book("ai", fixture, lambda session: session.ai_reviews)
    matched_ai = _process_matched_ai(fixture, baseline)
    hashes = {
        "baseline": canonical_hash(baseline),
        "ai": canonical_hash(ai),
        "matched_ai": canonical_hash(matched_ai),
    }
    chain = hashlib.sha256(
        json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    hashes["chain"] = chain
    return ReplayResult(
        schema_version=1,
        protocol_id=fixture.protocol_id,
        policy=fixture.policy,
        sessions=tuple(session.session for session in fixture.sessions),
        baseline=baseline,
        ai=ai,
        matched_ai=matched_ai,
        state_hashes=hashes,
        run_status="REPLAY_COMPLETE",
    )


def assert_hash_chain(result: ReplayResult, expected_chain: str | None = None) -> str:
    """Refuse replay state with a broken baseline/AI hash chain."""
    payload = {
        "baseline": result.state_hashes.get("baseline"),
        "ai": result.state_hashes.get("ai"),
        "matched_ai": result.state_hashes.get("matched_ai"),
    }
    if canonical_hash(result.baseline) != payload["baseline"]:
        raise ReplayError("Baseline replay state hash does not match its content")
    if canonical_hash(result.ai) != payload["ai"]:
        raise ReplayError("AI replay state hash does not match its content")
    if canonical_hash(result.matched_ai) != payload["matched_ai"]:
        raise ReplayError("Matched AI replay state hash does not match its content")
    chain = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if result.state_hashes.get("chain") != chain:
        raise ReplayError("Replay state hash chain is broken")
    if expected_chain is not None and chain != expected_chain:
        raise ReplayError("Replay state does not extend the expected hash chain")
    return chain
