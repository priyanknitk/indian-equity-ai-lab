"""Immutable cash, settlement, fill, and position transitions."""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from indian_equity_ai.swing.contracts import (
    BookState,
    Event,
    Intent,
    LedgerEvent,
    OpenQuote,
    PositionLot,
    Receivable,
    RiskPolicy,
    SessionTransition,
)
from indian_equity_ai.swing.risk import RiskError, policy_hash, verified_nav_paise


class LedgerError(RuntimeError):
    """Raised when event evidence or immutable transitions are invalid."""


def initial_book(book: str, policy: RiskPolicy) -> BookState:
    return BookState(
        schema_version=1,
        book=book,
        policy_hash=policy_hash(policy),
        session=None,
        available_cash_paise=policy.initial_cash_paise,
    )


def _identity_key(identity) -> str:
    return (
        f"{identity.exchange}|{identity.segment}|{identity.isin}|"
        f"{identity.series}|{identity.exchange_instrument_id}"
    )


def _event_id(
    book: str, sequence: int, session: date, intent_id: str, event_type: str
) -> str:
    material = f"{book}|{sequence}|{session}|{intent_id}|{event_type}"
    return hashlib.sha256(material.encode()).hexdigest()


def _price(raw: int, bps: int, *, buy: bool, tick: int) -> int:
    adjustment = Decimal(raw) * (1 + (Decimal(bps) / 10_000) * (1 if buy else -1))
    rounding = ROUND_CEILING if buy else ROUND_FLOOR
    return int((adjustment / tick).to_integral_value(rounding=rounding)) * tick


def _validate_quote(quote: OpenQuote, intent: Intent, policy: RiskPolicy) -> list[str]:
    if quote.session != intent.earliest_attempt_session:
        return ["wrong_open_session"]
    if _identity_key(quote.identity) != _identity_key(intent.identity):
        return ["identity_mismatch"]
    if quote.raw_open_paise % quote.tick_paise:
        return ["open_not_tick_aligned"]
    if quote.tradability_status not in {"verified", "modeled_small_trader"}:
        return [f"tradability_{quote.tradability_status}"]
    if quote.opening_capacity_status not in {"verified", "modeled_small_trader"}:
        return ["opening_capacity_unknown"]
    if intent.quantity % quote.lot_size:
        return ["invalid_lot"]
    if intent.quantity > quote.available_quantity:
        return ["over_capacity"]
    if not quote.evidence_ids:
        return ["missing_open_evidence"]
    del policy
    return []


def _blocked_event(
    *,
    state: BookState,
    session: date,
    sequence: int,
    intent_id: str,
    lot_id: str | None,
    quantity: int,
    reason: str,
    disposition: str,
    cash: int,
    unsettled: int,
    quote: OpenQuote | None = None,
) -> LedgerEvent:
    event = Event(
        event_id=_event_id(state.book, sequence, session, intent_id, "non_fill"),
        book=state.book,
        sequence=sequence,
        parent_intent_id=intent_id,
        parent_lot_id=lot_id,
        effective_session=session,
        observed_at=(
            quote.observed_at
            if quote is not None
            else datetime.combine(session, datetime.min.time(), UTC)
        ),
        event_type="non_fill",
        quantity=quantity,
        raw_price_paise=quote.raw_open_paise if quote is not None else 0,
        fee_paise=0,
        available_cash_delta_paise=0,
        unsettled_cash_delta_paise=0,
        evidence_ids=quote.evidence_ids if quote is not None else (f"block:{reason}",),
        modeled=True,
    )
    return LedgerEvent(
        event=event,
        resulting_available_cash_paise=cash,
        resulting_unsettled_cash_paise=unsettled,
        resulting_quantity=quantity,
        disposition=disposition,
    )


def _settlement(
    state: BookState, session: date, events: list[LedgerEvent], sequence: int
) -> tuple[BookState, int]:
    settled = [row for row in state.receivables if row.settle_session <= session]
    pending = [row for row in state.receivables if row.settle_session > session]
    cash = state.available_cash_paise + sum(row.amount_paise for row in settled)
    for row in settled:
        sequence += 1
        event = Event(
            event_id=_event_id(state.book, sequence, session, row.source_event_id, "settlement"),
            book=state.book,
            sequence=sequence,
            parent_intent_id=row.source_event_id,
            parent_lot_id=None,
            effective_session=session,
            observed_at=datetime.combine(
                session, datetime.min.time(), UTC
            ),
            event_type="settlement",
            quantity=0,
            raw_price_paise=0,
            fee_paise=0,
            available_cash_delta_paise=row.amount_paise,
            unsettled_cash_delta_paise=-row.amount_paise,
            evidence_ids=(row.receivable_id,),
            modeled=True,
        )
        events.append(LedgerEvent(
            event=event,
            resulting_available_cash_paise=cash,
            resulting_unsettled_cash_paise=sum(item.amount_paise for item in pending),
            resulting_quantity=0,
            disposition="applied",
        ))
    return state.model_copy(update={
        "available_cash_paise": cash,
        "receivables": tuple(pending),
    }), sequence


def _split_positions(
    state: BookState,
    splits: Mapping[str, tuple[int, int]],
) -> BookState:
    positions = []
    for position in state.positions:
        ratio = splits.get(position.identity.isin)
        if ratio is None:
            positions.append(position)
            continue
        numerator, denominator = ratio
        if min(numerator, denominator) <= 0:
            raise LedgerError(f"Invalid split ratio for {position.identity.isin}")
        quantity, remainder = divmod(position.quantity * numerator, denominator)
        if remainder or quantity <= 0:
            raise LedgerError(
                f"Unmodeled fractional entitlement for {position.identity.isin}"
            )
        positions.append(position.model_copy(update={
            "quantity": quantity,
            "cost_basis_paise": position.cost_basis_paise,
        }))
    return state.model_copy(update={"positions": tuple(positions)})


def process_open(
    state: BookState,
    session: date,
    policy: RiskPolicy,
    entry_intents: Sequence[Intent],
    quotes: Mapping[str, OpenQuote],
    marks: Mapping[str, int],
    *,
    next_session: date,
    entry_due_sessions: Mapping[str, date],
    splits: Mapping[str, tuple[int, int]] | None = None,
) -> SessionTransition:
    """Apply one observed open in settlement -> actions -> exits -> entries order."""
    if state.policy_hash != policy_hash(policy):
        raise LedgerError("State policy hash does not match execution policy")
    if policy.settlement_sessions != 1:
        raise LedgerError(
            "process_open currently requires an explicit one-session settlement policy"
        )
    if state.session is not None and session <= state.session:
        raise LedgerError("Ledger sessions must be strictly increasing")
    if len({intent.intent_id for intent in entry_intents}) != len(entry_intents):
        raise LedgerError("Duplicate intent IDs in one open")
    events: list[LedgerEvent] = []
    sequence = state.last_event_sequence
    working, sequence = _settlement(state, session, events, sequence)
    working = _split_positions(working, splits or {})
    blockers = []
    positions = {position.identity.isin: position for position in working.positions}
    receivables = list(working.receivables)
    cash = working.available_cash_paise
    capacity_used: dict[str, int] = {}

    for position in tuple(sorted(positions.values(), key=lambda item: item.lot_id)):
        if session < position.due_session:
            continue
        quote = quotes.get(position.identity.isin)
        if quote is None:
            blockers.append(f"{position.lot_id}:missing_open")
            sequence += 1
            events.append(_blocked_event(
                state=state,
                session=session,
                sequence=sequence,
                intent_id=f"exit-{position.lot_id}-{session.isoformat()}",
                lot_id=position.lot_id,
                quantity=position.quantity,
                reason="missing_open",
                disposition="pending",
                cash=cash,
                unsettled=sum(item.amount_paise for item in receivables),
            ))
            continue
        synthetic_intent = Intent(
            intent_id=f"exit-{position.lot_id}-{session.isoformat()}",
            book=state.book,
            decision_id=position.decision_id,
            identity=position.identity,
            side="sell",
            quantity=position.quantity,
            reason="time_exit",
            earliest_attempt_session=session,
            expires_after_session=session,
            policy_hash=state.policy_hash,
            risk_checks=("mandatory_time_exit",),
        )
        reasons = _validate_quote(quote, synthetic_intent, policy)
        if reasons:
            reason = "|".join(reasons)
            blockers.append(f"{position.lot_id}:{reason}")
            sequence += 1
            events.append(_blocked_event(
                state=state,
                session=session,
                sequence=sequence,
                intent_id=synthetic_intent.intent_id,
                lot_id=position.lot_id,
                quantity=position.quantity,
                reason=reason,
                disposition="pending",
                cash=cash,
                unsettled=sum(item.amount_paise for item in receivables),
                quote=quote,
            ))
            continue
        price = _price(
            quote.raw_open_paise,
            policy.adverse_exit_slippage_bps,
            buy=False,
            tick=quote.tick_paise,
        )
        if capacity_used.get(position.identity.isin, 0) + position.quantity > (
            quote.available_quantity
        ):
            blockers.append(f"{position.lot_id}:over_capacity")
            sequence += 1
            events.append(_blocked_event(
                state=state,
                session=session,
                sequence=sequence,
                intent_id=synthetic_intent.intent_id,
                lot_id=position.lot_id,
                quantity=position.quantity,
                reason="over_capacity",
                disposition="pending",
                cash=cash,
                unsettled=sum(item.amount_paise for item in receivables),
                quote=quote,
            ))
            continue
        proceeds = position.quantity * price - quote.exit_fee_paise
        if proceeds <= 0:
            raise LedgerError(f"Exit fees exceed proceeds for {position.lot_id}")
        sequence += 1
        event = Event(
            event_id=_event_id(
                state.book, sequence, session, synthetic_intent.intent_id, "fill"
            ),
            book=state.book,
            sequence=sequence,
            parent_intent_id=synthetic_intent.intent_id,
            parent_lot_id=position.lot_id,
            effective_session=session,
            observed_at=quote.observed_at,
            event_type="fill",
            quantity=position.quantity,
            raw_price_paise=quote.raw_open_paise,
            fee_paise=quote.exit_fee_paise,
            available_cash_delta_paise=0,
            unsettled_cash_delta_paise=proceeds,
            evidence_ids=quote.evidence_ids,
            modeled=True,
        )
        receivable = Receivable(
            receivable_id=f"receivable-{event.event_id}",
            identity=position.identity,
            amount_paise=proceeds,
            settle_session=next_session,
            source_event_id=event.event_id,
        )
        receivables.append(receivable)
        del positions[position.identity.isin]
        capacity_used[position.identity.isin] = (
            capacity_used.get(position.identity.isin, 0) + position.quantity
        )
        events.append(LedgerEvent(
            event=event,
            resulting_available_cash_paise=cash,
            resulting_unsettled_cash_paise=sum(item.amount_paise for item in receivables),
            resulting_quantity=position.quantity,
            disposition="filled",
        ))

    for intent in entry_intents:
        if intent.side != "buy" or intent.reason != "entry":
            raise LedgerError(f"Only entry intents may enter the entry queue: {intent.intent_id}")
        quote = quotes.get(intent.identity.isin)
        if quote is None:
            blockers.append(f"{intent.intent_id}:missing_open")
            sequence += 1
            events.append(_blocked_event(
                state=state,
                session=session,
                sequence=sequence,
                intent_id=intent.intent_id,
                lot_id=None,
                quantity=intent.quantity,
                reason="missing_open",
                disposition="not_filled",
                cash=cash,
                unsettled=sum(item.amount_paise for item in receivables),
            ))
            continue
        reasons = _validate_quote(quote, intent, policy)
        if intent.earliest_attempt_session < session:
            reasons.append("expired_unattempted_intent")
        if intent.expires_after_session < session:
            reasons.append("expired_intent")
        if reasons:
            reason = "|".join(reasons)
            blockers.append(f"{intent.intent_id}:{reason}")
            sequence += 1
            events.append(_blocked_event(
                state=state,
                session=session,
                sequence=sequence,
                intent_id=intent.intent_id,
                lot_id=None,
                quantity=intent.quantity,
                reason=reason,
                disposition="not_filled",
                cash=cash,
                unsettled=sum(item.amount_paise for item in receivables),
                quote=quote,
            ))
            continue
        if intent.identity.isin in positions:
            blockers.append(f"{intent.intent_id}:already_held")
            continue
        if capacity_used.get(intent.identity.isin, 0) + intent.quantity > (
            quote.available_quantity
        ):
            blockers.append(f"{intent.intent_id}:over_capacity_after_exits")
            sequence += 1
            events.append(_blocked_event(
                state=state,
                session=session,
                sequence=sequence,
                intent_id=intent.intent_id,
                lot_id=None,
                quantity=intent.quantity,
                reason="over_capacity_after_exits",
                disposition="not_filled",
                cash=cash,
                unsettled=sum(item.amount_paise for item in receivables),
                quote=quote,
            ))
            continue
        price = _price(
            quote.raw_open_paise,
            policy.adverse_entry_slippage_bps,
            buy=True,
            tick=quote.tick_paise,
        )
        total = intent.quantity * price + quote.entry_fee_paise
        if total > cash:
            blockers.append(f"{intent.intent_id}:insufficient_settled_cash_at_open")
            sequence += 1
            events.append(_blocked_event(
                state=state,
                session=session,
                sequence=sequence,
                intent_id=intent.intent_id,
                lot_id=None,
                quantity=intent.quantity,
                reason="insufficient_settled_cash_at_open",
                disposition="not_filled",
                cash=cash,
                unsettled=sum(item.amount_paise for item in receivables),
                quote=quote,
            ))
            continue
        sequence += 1
        event = Event(
            event_id=_event_id(state.book, sequence, session, intent.intent_id, "fill"),
            book=state.book,
            sequence=sequence,
            parent_intent_id=intent.intent_id,
            parent_lot_id=None,
            effective_session=session,
            observed_at=quote.observed_at,
            event_type="fill",
            quantity=intent.quantity,
            raw_price_paise=quote.raw_open_paise,
            fee_paise=quote.entry_fee_paise,
            available_cash_delta_paise=-total,
            unsettled_cash_delta_paise=0,
            evidence_ids=quote.evidence_ids,
            modeled=True,
        )
        due_session = entry_due_sessions.get(intent.intent_id)
        if due_session is None or due_session <= session:
            raise LedgerError(
                f"Missing future exchange-session exit date for {intent.intent_id}"
            )
        position = PositionLot(
            lot_id=f"lot-{event.event_id}",
            decision_id=intent.decision_id,
            identity=intent.identity,
            quantity=intent.quantity,
            entry_session=session,
            due_session=due_session,
            cost_basis_paise=total,
            policy_hash=state.policy_hash,
            entry_event_id=event.event_id,
        )
        positions[intent.identity.isin] = position
        cash -= total
        capacity_used[intent.identity.isin] = (
            capacity_used.get(intent.identity.isin, 0) + intent.quantity
        )
        events.append(LedgerEvent(
            event=event,
            resulting_available_cash_paise=cash,
            resulting_unsettled_cash_paise=sum(item.amount_paise for item in receivables),
            resulting_quantity=intent.quantity,
            disposition="filled",
        ))

    event_ids = [row.event.event_id for row in events]
    if len(event_ids) != len(set(event_ids)):
        raise LedgerError("Duplicate event ID generated")
    if set(event_ids) & set(state.event_ids):
        raise LedgerError("Event IDs collide with existing ledger history")
    observed_marks = {}
    missing_marks = []
    for position in positions.values():
        mark = marks.get(position.identity.isin)
        if mark is None or mark <= 0:
            missing_marks.append(position.identity.isin)
        else:
            observed_marks[position.identity.isin] = mark
    if missing_marks:
        blockers.append("missing_held_mark:" + "|".join(sorted(missing_marks)))
    if cash < 0:
        raise LedgerError("Available cash became negative")
    if len(positions) > policy.maximum_positions:
        raise LedgerError("Ledger exceeds maximum position count")
    new_state = state.model_copy(update={
        "session": session,
        "available_cash_paise": cash,
        "receivables": tuple(receivables),
        "positions": tuple(sorted(positions.values(), key=lambda item: item.lot_id)),
        "marks": observed_marks,
        "event_ids": tuple(state.event_ids) + tuple(event_ids),
        "last_event_sequence": sequence,
    })
    try:
        nav = verified_nav_paise(new_state)
    except RiskError as exc:
        if "missing marks" not in str(exc):
            raise LedgerError(str(exc)) from exc
        nav = None
    if missing_marks and nav is not None:
        raise LedgerError("Missing marks unexpectedly allowed a NAV")
    return SessionTransition(
        state=new_state,
        events=tuple(events),
        blockers=tuple(sorted(blockers)),
        nav_paise=nav,
    )
