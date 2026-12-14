"""Synthetic-only open replay for testing cash, settlement and position invariants."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import pairwise
from typing import Literal

# Prices and fees are integer paise; all evidence and policy are fixture inputs.
Instrument = tuple[str, str]  # ISIN, series; never substituted


@dataclass(frozen=True, slots=True)
class SyntheticOpen:
    price: int
    capacity: int
    lot: int
    tick: int
    fee: int

    def __post_init__(self) -> None:
        if min(self.price, self.lot, self.tick) <= 0 or min(self.capacity, self.fee) < 0:
            raise ValueError("Invalid synthetic open price, capacity, lot, tick or fee")
        if self.price % self.tick:
            raise ValueError("Synthetic open price must be on tick")


@dataclass(frozen=True, slots=True)
class EntryIntent:
    instrument: Instrument
    quantity: int
    holding_sessions: int

    def __post_init__(self) -> None:
        if self.quantity <= 0 or self.holding_sessions <= 0:
            raise ValueError("Entry quantity and holding sessions must be positive")


@dataclass(frozen=True, slots=True)
class SyntheticSession:
    day: date
    opens: Mapping[Instrument, SyntheticOpen] = field(default_factory=dict)
    marks: Mapping[Instrument, int] = field(default_factory=dict)
    splits: Mapping[Instrument, tuple[int, int]] = field(default_factory=dict)
    entries_after_close: tuple[EntryIntent, ...] = ()


@dataclass(frozen=True, slots=True)
class LedgerEvent:
    day: date
    kind: Literal["entry", "exit", "split", "settlement"]
    instrument: Instrument
    state: str
    quantity: int = 0
    price: int | None = None
    fee: int = 0
    available_cash_delta: int = 0
    unsettled_cash_delta: int = 0


@dataclass(frozen=True, slots=True)
class DailyLedger:
    day: date
    available_cash: int
    unsettled_cash: int
    holdings: tuple[tuple[Instrument, int], ...]
    missing_marks: tuple[Instrument, ...]
    nav: int | None


@dataclass(frozen=True, slots=True)
class SyntheticReplay:
    events: tuple[LedgerEvent, ...]
    daily: tuple[DailyLedger, ...]
    blockers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Position:
    quantity: int
    due_index: int


def _open_blocker(quote: SyntheticOpen | None, quantity: int) -> str | None:
    if quote is None:
        return "no_open"
    if quantity % quote.lot:
        return "invalid_lot"
    if quantity > quote.capacity:
        return "over_capacity"
    return None


def replay_synthetic_opens(
    sessions: Sequence[SyntheticSession], *, initial_cash: int, settlement_sessions: int
) -> SyntheticReplay:
    """Replay explicit synthetic opens, with no market-data or strategy adapter."""
    if initial_cash <= 0 or settlement_sessions < 1:
        raise ValueError("Positive starting cash and fixture settlement lag are required")
    if not sessions or any(a.day >= b.day for a, b in pairwise(sessions)):
        raise ValueError("Synthetic sessions must be nonempty and strictly increasing")
    if sessions[-1].entries_after_close:
        raise ValueError("Final session cannot contain intents without a next open")

    cash = initial_cash
    unsettled = 0
    positions: dict[Instrument, _Position] = {}
    settlements: dict[int, list[tuple[Instrument, int]]] = {}
    events = []
    daily = []
    blockers = set()
    queued: tuple[EntryIntent, ...] = ()
    for index, session in enumerate(sessions):
        day = session.day
        for instrument, amount in settlements.pop(index, []):
            cash += amount
            unsettled -= amount
            events.append(LedgerEvent(
                day, "settlement", instrument, "settled",
                available_cash_delta=amount, unsettled_cash_delta=-amount,
            ))
        for instrument, (numerator, denominator) in sorted(session.splits.items()):
            if min(numerator, denominator) <= 0:
                raise ValueError(f"Invalid synthetic split ratio for {instrument} on {day}")
            held = positions.get(instrument)
            if held is None:
                continue
            quantity, remainder = divmod(held.quantity * numerator, denominator)
            if remainder:
                raise ValueError(f"Unmodeled fractional entitlement for {instrument} on {day}")
            positions[instrument] = _Position(quantity, held.due_index)
            events.append(LedgerEvent(day, "split", instrument, "applied", quantity=quantity))

        used: dict[Instrument, int] = {}
        for instrument, held in sorted(positions.items()):
            if held.due_index > index:
                continue
            quote = session.opens.get(instrument)
            reason = _open_blocker(quote, held.quantity)
            if quote is None or reason is not None:
                events.append(LedgerEvent(day, "exit", instrument, reason or "no_open"))
                continue
            proceeds = held.quantity * quote.price - quote.fee
            if proceeds < 0:
                events.append(LedgerEvent(day, "exit", instrument, "fees_exceed_proceeds"))
                continue
            unsettled += proceeds
            settlements.setdefault(index + settlement_sessions, []).append((instrument, proceeds))
            used[instrument] = held.quantity
            del positions[instrument]
            events.append(LedgerEvent(
                day, "exit", instrument, "filled", held.quantity, quote.price, quote.fee,
                unsettled_cash_delta=proceeds,
            ))

        for intent in queued:
            instrument, quantity = intent.instrument, intent.quantity
            quote = session.opens.get(instrument)
            reason = _open_blocker(quote, quantity)
            if instrument in positions:
                reason = "already_held"
            if reason is not None or quote is None:
                events.append(LedgerEvent(day, "entry", instrument, reason or "no_open"))
                continue
            if used.get(instrument, 0) + quantity > quote.capacity:
                events.append(LedgerEvent(day, "entry", instrument, "over_capacity"))
                continue
            cost = quantity * quote.price + quote.fee
            if cost > cash:
                events.append(LedgerEvent(day, "entry", instrument, "insufficient_settled_cash"))
                continue
            cash -= cost
            positions[instrument] = _Position(quantity, index + intent.holding_sessions)
            events.append(LedgerEvent(
                day, "entry", instrument, "filled", quantity, quote.price, quote.fee,
                available_cash_delta=-cost,
            ))

        holdings = tuple((instrument, position.quantity) for instrument, position in
                         sorted(positions.items()))
        missing = tuple(instrument for instrument, _ in holdings
                        if session.marks.get(instrument, 0) <= 0)
        if missing:
            blockers.add("missing_held_mark")
        nav = None if missing else cash + unsettled + sum(
            session.marks[instrument] * quantity for instrument, quantity in holdings
        )
        daily.append(DailyLedger(day, cash, unsettled, holdings, missing, nav))
        queued = session.entries_after_close
    if positions:
        blockers.add("unliquidated_holdings")
    if unsettled:
        blockers.add("pending_settlement")
    return SyntheticReplay(tuple(events), tuple(daily), tuple(sorted(blockers)))
