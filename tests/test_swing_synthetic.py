from datetime import date

import pytest

from indian_equity_ai.research.swing_synthetic import (
    EntryIntent,
    SyntheticOpen,
    SyntheticSession,
    replay_synthetic_opens,
)

A = ("SYNTH-A", "EQ")
B = ("SYNTH-B", "EQ")
A_OTHER_SERIES = ("SYNTH-A", "BE")


def _day(day: int, **kwargs) -> SyntheticSession:
    return SyntheticSession(date(2025, 1, day), **kwargs)


def _open(price: int, *, capacity: int = 100, lot: int = 1, fee: int = 0) -> SyntheticOpen:
    return SyntheticOpen(price, capacity, lot, 1, fee)


def test_next_open_gap_overlap_and_terminal_settlement():
    sessions = [
        _day(2, opens={A: _open(80)}, entries_after_close=(EntryIntent(A, 4, 2),)),
        _day(3, opens={A: _open(110, fee=5)}, marks={A: 110},
             entries_after_close=(EntryIntent(B, 4, 2),)),
        _day(6, opens={B: _open(100, fee=5)}, marks={A: 112, B: 101}),
        _day(7, opens={A: _open(120, fee=5)}, marks={B: 100}),
        _day(8, opens={B: _open(90, fee=5)}),
        _day(9),
    ]
    replay = replay_synthetic_opens(sessions, initial_cash=1_000, settlement_sessions=1)
    assert replay == replay_synthetic_opens(sessions, initial_cash=1_000, settlement_sessions=1)
    assert [(event.day.day, event.kind, event.price) for event in replay.events] == [
        (3, "entry", 110), (6, "entry", 100), (7, "exit", 120), (8, "settlement", None),
        (8, "exit", 90), (9, "settlement", None),
    ]
    assert replay.daily[2].holdings == ((A, 4), (B, 4))
    assert replay.daily[3].unsettled_cash == 475
    assert replay.daily[-1].available_cash == replay.daily[-1].nav == 980
    assert not replay.blockers


def test_no_series_substitution_missing_mark_and_retained_exit():
    replay = replay_synthetic_opens([
        _day(2, entries_after_close=(EntryIntent(A, 2, 1),)),
        _day(3, opens={A: _open(100)}, marks={A: 100}),
        _day(6, opens={A_OTHER_SERIES: _open(90)}),
        _day(7, opens={A: _open(90, capacity=1)}, marks={A: 90}),
        _day(8, opens={A: _open(85)}),
    ], initial_cash=1_000, settlement_sessions=1)
    exits = [event for event in replay.events if event.kind == "exit"]
    assert [event.state for event in exits] == ["no_open", "over_capacity", "filled"]
    assert replay.daily[2].nav is None
    assert replay.daily[2].holdings == ((A, 2),)
    assert replay.daily[-1].unsettled_cash == 170
    assert replay.blockers == ("missing_held_mark", "pending_settlement")


def test_split_before_exit_and_no_same_session_use_of_sale_proceeds():
    replay = replay_synthetic_opens([
        _day(2, entries_after_close=(EntryIntent(A, 2, 1),)),
        _day(3, opens={A: _open(100)}, marks={A: 100},
             entries_after_close=(EntryIntent(B, 1, 2),)),
        _day(6, opens={A: _open(50), B: _open(100)}, splits={A: (2, 1)}),
        _day(7, opens={B: _open(100)}),
    ], initial_cash=200, settlement_sessions=1)
    assert [(e.kind, e.state) for e in replay.events] == [
        ("entry", "filled"), ("split", "applied"), ("exit", "filled"),
        ("entry", "insufficient_settled_cash"), ("settlement", "settled"),
    ]
    assert replay.events[2].quantity == 4
    assert replay.daily[1].nav == replay.daily[2].nav == replay.daily[3].nav == 200


def test_unavailable_entries_expire_and_unliquidated_holdings_block():
    replay = replay_synthetic_opens([
        _day(2, entries_after_close=(EntryIntent(A, 3, 1), EntryIntent(B, 1, 1))),
        _day(3, opens={A: _open(50, lot=2)}),
        _day(6, opens={A: _open(50), B: _open(50)},
             entries_after_close=(EntryIntent(A, 2, 3),)),
        _day(7, opens={A: _open(50)}, marks={A: 50}),
    ], initial_cash=200, settlement_sessions=1)
    assert [event.state for event in replay.events] == ["invalid_lot", "no_open", "filled"]
    assert replay.blockers == ("unliquidated_holdings",)


def test_fractional_entitlement_is_not_silently_rounded():
    with pytest.raises(ValueError, match="fractional entitlement"):
        replay_synthetic_opens([
            _day(2, entries_after_close=(EntryIntent(A, 1, 1),)),
            _day(3, opens={A: _open(100)}, marks={A: 100}),
            _day(6, splits={A: (3, 2)}),
        ], initial_cash=100, settlement_sessions=1)
