from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from indian_equity_ai.swing.cli import DEFAULT_FIXTURE
from indian_equity_ai.swing.contracts import (
    Identity,
    Intent,
    OpenQuote,
    RiskCandidate,
    RiskPolicy,
)
from indian_equity_ai.swing.daily import load_demo_input
from indian_equity_ai.swing.ledger import LedgerError, initial_book, process_open
from indian_equity_ai.swing.risk import propose_entry_intents, verified_nav_paise

D1 = date(2025, 1, 2)
D2 = date(2025, 1, 3)
D6 = date(2025, 1, 9)
D7 = date(2025, 1, 10)


def _identity(symbol="GOLD", isin="INE-GOLD"):
    return Identity(
        exchange="NSE",
        segment="CM",
        isin=isin,
        series="EQ",
        symbol=symbol,
        exchange_instrument_id=f"ID-{symbol}",
    )


def _quote(identity, day, price, *, capacity=100, lot=1, fee=0, status="verified"):
    return OpenQuote(
        identity=identity,
        observed_at=datetime(day.year, day.month, day.day, 9, 15, tzinfo=UTC),
        session=day,
        raw_open_paise=price,
        available_quantity=capacity,
        lot_size=lot,
        tick_paise=1,
        entry_fee_paise=fee,
        exit_fee_paise=fee,
        tradability_status=status,
        opening_capacity_status="verified",
        evidence_ids=("open-evidence",),
    )


def _intent(state, identity, quantity, session):
    return Intent(
        intent_id=f"intent-{identity.symbol}-{session}",
        book=state.book,
        decision_id=f"decision-{identity.symbol}",
        identity=identity,
        side="buy",
        quantity=quantity,
        reason="entry",
        earliest_attempt_session=session,
        expires_after_session=session,
        policy_hash=state.policy_hash,
        risk_checks=("fixture",),
    )


def _policy(**updates):
    values = {
        "schema_version": 1,
        "initial_cash_paise": 1_000_000,
        "maximum_positions": 10,
        "new_position_nav_fraction": Decimal("0.10"),
        "holding_sessions": 5,
        "settlement_sessions": 1,
        "fee_reserve_paise": 0,
    }
    values.update(updates)
    return RiskPolicy.model_validate(values)


def test_golden_ledger_cash_nav_and_unsettled_proceeds():
    policy = _policy()
    state = initial_book("baseline", policy)
    identity = _identity()
    intent = _intent(state, identity, 10, D2)

    entered = process_open(
        state,
        D2,
        policy,
        (intent,),
        {identity.isin: _quote(identity, D2, 10_000)},
        {identity.isin: 10_500},
        next_session=D6,
        entry_due_sessions={intent.intent_id: D6},
    )
    assert entered.state.available_cash_paise == 900_000
    assert entered.nav_paise == 1_005_000
    assert entered.events[0].event.event_type == "fill"

    exited = process_open(
        entered.state,
        D6,
        policy,
        (),
        {identity.isin: _quote(identity, D6, 10_200)},
        {},
        next_session=D7,
        entry_due_sessions={},
    )
    assert exited.state.available_cash_paise == 900_000
    assert exited.state.positions == ()
    assert exited.state.receivables[0].amount_paise == 102_000
    assert exited.nav_paise == 1_002_000

    settled = process_open(
        exited.state,
        D7,
        policy,
        (),
        {},
        {},
        next_session=date(2025, 1, 13),
        entry_due_sessions={},
    )
    assert settled.state.available_cash_paise == 1_002_000
    assert settled.state.receivables == ()
    assert settled.nav_paise == 1_002_000
    assert [row.event.event_type for row in settled.events] == ["settlement"]


def test_side_specific_fees_and_adverse_slippage_reconcile_every_event():
    policy = _policy(
        adverse_entry_slippage_bps=100,
        adverse_exit_slippage_bps=100,
    )
    state = initial_book("ai", policy)
    identity = _identity()
    intent = _intent(state, identity, 10, D2)
    entered = process_open(
        state,
        D2,
        policy,
        (intent,),
        {identity.isin: _quote(identity, D2, 10_000, fee=500)},
        {identity.isin: 10_500},
        next_session=D6,
        entry_due_sessions={intent.intent_id: D6},
    )
    assert entered.events[0].event.available_cash_delta_paise == -101_500
    assert entered.state.available_cash_paise == 898_500
    assert entered.events[0].event.fee_paise == 500

    exited = process_open(
        entered.state,
        D6,
        policy,
        (),
        {identity.isin: _quote(identity, D6, 10_200, fee=300)},
        {},
        next_session=D7,
        entry_due_sessions={},
    )
    assert exited.events[0].event.raw_price_paise == 10_200
    assert exited.state.receivables[0].amount_paise == 100_680


def test_cash_contention_uses_rank_order_and_slot_budget():
    demo = load_demo_input(DEFAULT_FIXTURE)
    policy = _policy(initial_cash_paise=200_000, maximum_positions=1)
    state = initial_book("baseline", policy)
    accepted = tuple(
        review.model_copy(update={"action": "accept"})
        for review in demo.reviews
    )
    candidates = tuple(
        RiskCandidate(
            candidate=candidate.model_copy(update={
                "raw_reference_close_paise": 20_000,
                "adjusted_close_paise": 20_000,
            }),
            decision_id=accepted[index].decision_id,
            decision_close_paise=20_000,
            lot_size=1,
        )
        for index, candidate in enumerate(demo.candidates)
    )

    intents, vetoes = propose_entry_intents(
        state, candidates, accepted, policy, D2
    )

    assert [intent.identity.symbol for intent in intents] == ["ALPHA"]
    assert any(intent.quantity == 1 for intent in intents)
    assert any(reason.endswith("position_limit") for reason in vetoes)


def test_risk_rejects_pyramiding_stale_marks_and_policy_mismatch():
    demo = load_demo_input(DEFAULT_FIXTURE)
    policy = _policy()
    state = initial_book("ai", policy)
    identity = demo.candidates[0].identity
    intent = _intent(state, identity, 1, D2)
    entered = process_open(
        state,
        D2,
        policy,
        (intent,),
        {identity.isin: _quote(identity, D2, 10_200, fee=0)},
        {identity.isin: 10_000},
        next_session=D6,
        entry_due_sessions={intent.intent_id: D6},
    )
    candidate = RiskCandidate(
        candidate=demo.candidates[0],
        decision_id=demo.reviews[0].decision_id,
        decision_close_paise=10_200,
        lot_size=1,
    )
    intents, vetoes = propose_entry_intents(
        entered.state, (candidate,), (demo.reviews[0],), policy, D6
    )
    assert intents == ()
    assert vetoes == (
        "decision-alpha-2025-01-10:already_held",
    )

    stale = entered.state.model_copy(update={"marks": {}})
    with pytest.raises(RuntimeError, match="missing marks"):
        propose_entry_intents(stale, (), (), policy, D6)
    with pytest.raises(RuntimeError, match="policy hash"):
        propose_entry_intents(
            state.model_copy(update={"policy_hash": "0" * 64}),
            (),
            (),
            policy,
            D2,
        )


def test_blocked_exit_retries_without_freeing_slot_and_missing_mark_blocks_nav():
    policy = _policy()
    state = initial_book("baseline", policy)
    identity = _identity()
    intent = _intent(state, identity, 2, D2)
    entered = process_open(
        state,
        D2,
        policy,
        (intent,),
        {identity.isin: _quote(identity, D2, 10_000)},
        {},
        next_session=D6,
        entry_due_sessions={intent.intent_id: D6},
    )
    assert entered.nav_paise is None
    assert entered.state.positions[0].quantity == 2

    blocked = process_open(
        entered.state,
        D6,
        policy,
        (),
        {identity.isin: _quote(
            identity, D6, 9_000, capacity=1, status="verified"
        )},
        {identity.isin: 9_000},
        next_session=D7,
        entry_due_sessions={},
    )
    assert blocked.state.positions == entered.state.positions
    assert any("over_capacity" in blocker for blocker in blocked.blockers)
    assert blocked.events[0].event.event_type == "non_fill"
    assert blocked.events[0].disposition == "pending"

    retried = process_open(
        blocked.state,
        D7,
        policy,
        (),
        {identity.isin: _quote(identity, D7, 8_500, capacity=10)},
        {},
        next_session=date(2025, 1, 13),
        entry_due_sessions={},
    )
    assert retried.state.positions == ()
    assert retried.state.receivables[0].amount_paise == 17_000


def test_split_quantity_change_and_no_series_substitution():
    policy = _policy()
    state = initial_book("baseline", policy)
    identity = _identity()
    intent = _intent(state, identity, 2, D2)
    entered = process_open(
        state,
        D2,
        policy,
        (intent,),
        {identity.isin: _quote(identity, D2, 10_000)},
        {identity.isin: 10_000},
        next_session=D6,
        entry_due_sessions={intent.intent_id: D6},
    )
    wrong_series = identity.model_copy(update={"series": "EQ"})
    exited = process_open(
        entered.state,
        D6,
        policy,
        (),
        {identity.isin: _quote(wrong_series, D6, 5_000)},
        {identity.isin: 5_000},
        next_session=D7,
        entry_due_sessions={},
        splits={identity.isin: (2, 1)},
    )
    assert exited.state.positions == ()
    assert exited.state.receivables[0].amount_paise == 20_000
    assert exited.nav_paise == 1_000_000


def test_fractional_split_and_duplicate_session_are_rejected():
    policy = _policy()
    state = initial_book("baseline", policy)
    identity = _identity()
    intent = _intent(state, identity, 1, D2)
    entered = process_open(
        state,
        D2,
        policy,
        (intent,),
        {identity.isin: _quote(identity, D2, 10_000)},
        {identity.isin: 10_000},
        next_session=D6,
        entry_due_sessions={intent.intent_id: D6},
    )
    with pytest.raises(LedgerError, match="fractional"):
        process_open(
            entered.state,
            D6,
            policy,
            (),
            {},
            {},
            next_session=D7,
            entry_due_sessions={},
            splits={identity.isin: (3, 2)},
        )
    with pytest.raises(LedgerError, match="strictly increasing"):
        process_open(
            entered.state,
            D2,
            policy,
            (),
            {},
            {},
            next_session=D6,
            entry_due_sessions={},
        )


def test_insufficient_cash_at_open_and_nav_invariant():
    policy = _policy(initial_cash_paise=200)
    state = initial_book("baseline", policy)
    identity = _identity()
    intent = _intent(state, identity, 2, D2)
    transition = process_open(
        state,
        D2,
        policy,
        (intent,),
        {identity.isin: _quote(identity, D2, 101, capacity=2)},
        {},
        next_session=D6,
        entry_due_sessions={intent.intent_id: D6},
    )
    assert transition.state.positions == ()
    assert transition.state.available_cash_paise == 200
    assert transition.blockers == (
        "intent-GOLD-2025-01-03:insufficient_settled_cash_at_open",
    )
    assert transition.events[0].event.event_type == "non_fill"
    assert transition.events[0].disposition == "not_filled"
    assert transition.nav_paise == 200
    assert transition.nav_paise == verified_nav_paise(transition.state)


def test_modeled_small_trader_evidence_remains_explicitly_modeled():
    policy = _policy(adverse_entry_slippage_bps=10)
    state = initial_book("baseline", policy)
    identity = _identity()
    intent = _intent(state, identity, 2, D2)
    quote = _quote(identity, D2, 10_000).model_copy(update={
        "tradability_status": "modeled_small_trader",
        "opening_capacity_status": "modeled_small_trader",
        "evidence_ids": (
            "daily-volume-proxy:1-percent",
            "scenario:adverse-slippage=10bps",
        ),
    })

    transition = process_open(
        state,
        D2,
        policy,
        (intent,),
        {identity.isin: quote},
        {identity.isin: 10_100},
        next_session=D6,
        entry_due_sessions={intent.intent_id: D6},
    )

    assert transition.events[0].disposition == "filled"
    assert transition.events[0].event.modeled is True
    assert transition.events[0].event.evidence_ids == quote.evidence_ids


def test_replay_from_same_genesis_is_byte_equivalent():
    policy = _policy()
    identity = _identity()
    genesis = initial_book("baseline", policy)
    intent = _intent(genesis, identity, 2, D2)

    def replay():
        return process_open(
            genesis,
            D2,
            policy,
            (intent,),
            {identity.isin: _quote(identity, D2, 10_000)},
            {identity.isin: 10_500},
            next_session=D6,
            entry_due_sessions={intent.intent_id: D6},
        )

    first = replay()
    second = replay()
    assert first.model_dump_json() == second.model_dump_json()
    assert first.state.event_ids == tuple(row.event.event_id for row in first.events)
