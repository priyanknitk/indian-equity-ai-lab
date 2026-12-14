import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from typer.testing import CliRunner

import indian_equity_ai.swing.evaluate as evaluate_module
from indian_equity_ai.cli import app
from indian_equity_ai.swing.contracts import (
    BookReplay,
    BookState,
    BootstrapSummary,
    EvaluationProtocol,
    Event,
    Identity,
    Intent,
    LedgerEvent,
    ReplayResult,
    RiskPolicy,
    SessionTransition,
    canonical_hash,
)
from indian_equity_ai.swing.evaluate import evaluate_replay, load_protocol

START = date(2025, 1, 1)
SESSIONS = tuple(START + timedelta(days=index) for index in range(22))


def _identity(index=1):
    return Identity(
        exchange="NSE",
        segment="CM",
        isin=f"INE-{index}",
        series="EQ",
        symbol=f"S{index}",
        exchange_instrument_id=str(index),
    )


def _event(book, sequence, day, kind="fill"):
    event = Event(
        event_id=hashlib.sha256(f"{book}-{sequence}-{day}".encode()).hexdigest(),
        book=book,
        sequence=sequence,
        parent_intent_id=f"intent-{sequence}",
        parent_lot_id=f"lot-{sequence}" if sequence <= 5 else None,
        effective_session=day,
        observed_at=datetime(day.year, day.month, day.day, 15, 30, tzinfo=UTC),
        event_type=kind,
        quantity=1 if kind == "fill" else 0,
        raw_price_paise=100 if kind == "fill" else 0,
        fee_paise=0,
        available_cash_delta_paise=0,
        unsettled_cash_delta_paise=0,
        evidence_ids=(f"evidence:{sequence}",),
        modeled=True,
    )
    return LedgerEvent(
        event=event,
        resulting_available_cash_paise=1_000_000,
        resulting_unsettled_cash_paise=0,
        resulting_quantity=1 if kind == "fill" else 0,
        disposition="filled",
    )


def _book(name, navs, *, missing=False):
    state_transitions = []
    all_events = []
    for index, (day, nav) in enumerate(zip(SESSIONS, navs, strict=True)):
        events = ()
        if index == 0:
            events = tuple(_event(name, sequence, day) for sequence in range(1, 11))
            all_events.extend(event.event.event_id for event in events)
        state = BookState(
            schema_version=1,
            book=name,
            policy_hash="0" * 64,
            session=day,
            available_cash_paise=nav,
            event_ids=tuple(all_events),
            last_event_sequence=10 if index >= 0 else 0,
        )
        state_transitions.append(SessionTransition(
            state=state,
            events=events,
            blockers=(),
            nav_paise=None if missing and index == 3 else nav,
        ))
    intents = {}
    for day, decision_index in zip(SESSIONS[:5], range(5), strict=True):
        intents[day.isoformat()] = (Intent(
            intent_id=f"intent-{name}-{decision_index}",
            book=name,
            decision_id=f"decision-{decision_index}",
            identity=_identity(decision_index + 1),
            side="buy",
            quantity=1,
            reason="entry",
            earliest_attempt_session=day + timedelta(days=1),
            expires_after_session=day + timedelta(days=1),
            policy_hash="0" * 64,
            risk_checks=("fixture",),
        ),)
    final_state = state_transitions[-1].state
    return BookReplay(
        book=name,
        initial_state=BookState(
            schema_version=1,
            book=name,
            policy_hash="0" * 64,
            session=None,
            available_cash_paise=1_000_000,
        ),
        final_state=final_state,
        transitions=tuple(state_transitions),
        decision_intents=intents,
        risk_vetoes={day.isoformat(): () for day in SESSIONS},
    )


def _replay(*, ai_missing=False):
    baseline_navs = [
        1_000_000 + (index // 2) * 100
        for index in range(len(SESSIONS))
    ]
    ai_navs = [
        1_000_000 + (index // 2) * 500
        for index in range(len(SESSIONS))
    ]
    baseline = _book("baseline", baseline_navs)
    ai = _book("ai", ai_navs, missing=ai_missing)
    policy = RiskPolicy(schema_version=1)
    hashes = {
        "baseline": canonical_hash(baseline),
        "ai": canonical_hash(ai),
        "matched_ai": canonical_hash(ai.model_copy(update={"book": "matched_ai"})),
    }
    chain = hashlib.sha256(
        json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return ReplayResult(
        schema_version=1,
        protocol_id="protocol-v1",
        policy=policy,
        sessions=SESSIONS,
        baseline=baseline,
        ai=ai,
        matched_ai=ai.model_copy(update={"book": "matched_ai"}),
        state_hashes={**hashes, "chain": chain},
        run_status="REPLAY_COMPLETE",
    )


def _protocol(replay, **updates):
    values = {
        "schema_version": 1,
        "protocol_id": replay.protocol_id,
        "starts_on": SESSIONS[0],
        "ends_on": SESSIONS[-1],
        "minimum_sessions": 20,
        "minimum_distinct_decisions": 5,
        "minimum_closed_trades": 5,
        "block_size": 5,
        "bootstrap_draws": 100,
        "random_seed": 7,
        "maximum_drawdown": Decimal("0.20"),
        "adverse_cost_bps": 1,
        "frozen_replay_chain": replay.state_hashes["chain"],
    }
    values.update(updates)
    return EvaluationProtocol.model_validate(values)


def test_paired_returns_preserve_zero_days_and_compute_positive_interval():
    replay = _replay()
    result = evaluate_replay(
        replay,
        _protocol(replay),
        ai_cost_paise=(0 for _ in range(len(SESSIONS) - 1)),
    )

    assert result.status == "POSITIVE_RESULT"
    assert len(result.paired_returns) == len(SESSIONS) - 1
    assert any(row.difference == 0 for row in result.paired_returns)
    assert result.bootstrap is not None
    assert result.bootstrap.lower_95 >= 0
    assert result.mean_daily_difference and result.mean_daily_difference > 0
    assert result.adverse_cost_difference and result.adverse_cost_difference > 0
    assert result.random_veto_difference is not None
    assert 0 <= result.acceptance_rate <= 1


def test_unknown_nav_and_incomplete_liquidation_are_not_estimable():
    replay = _replay(ai_missing=True)
    result = evaluate_replay(replay, _protocol(replay))
    assert result.status == "NOT_ESTIMABLE"
    assert any("Required NAV" in reason for reason in result.blocking_reasons)

    position_state = replay.ai.final_state.model_copy(update={
        "positions": (
            replay.ai.final_state.positions
            or ()
        )
    })
    # Reusing an actual position contract is covered in ST-04; this mutation
    # checks that any receivable left at the tail blocks publication.
    from indian_equity_ai.swing.contracts import Receivable
    receivable = Receivable(
        receivable_id="receivable-tail",
        identity=_identity(),
        amount_paise=1,
        settle_session=SESSIONS[-1] + timedelta(days=1),
        source_event_id="event-tail",
    )
    final = position_state.model_copy(update={"receivables": (receivable,)})
    ai = replay.ai.model_copy(update={"final_state": final})
    replay = ReplayResult(
        schema_version=1,
        protocol_id=replay.protocol_id,
        policy=replay.policy,
        sessions=replay.sessions,
        baseline=replay.baseline,
        ai=ai,
        matched_ai=replay.matched_ai,
        state_hashes=replay.state_hashes,
        run_status=replay.run_status,
    )
    ai_hash = canonical_hash(ai)
    hashes = {
        "baseline": replay.state_hashes["baseline"],
        "ai": ai_hash,
        "matched_ai": replay.state_hashes["matched_ai"],
    }
    chain = hashlib.sha256(
        json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    replay = replay.model_copy(update={"state_hashes": {**hashes, "chain": chain}})
    result = evaluate_replay(replay, _protocol(replay))
    assert result.status == "NOT_ESTIMABLE"
    assert "incomplete_liquidation" in result.blocking_reasons


def test_model_costs_are_deducted_from_ai_nav_before_returns():
    replay = _replay()
    costs = tuple(100 for _ in range(len(SESSIONS) - 1))
    gross = evaluate_replay(replay, _protocol(replay))
    net = evaluate_replay(replay, _protocol(replay), ai_cost_paise=costs)
    assert net.ai.compounded_return < gross.ai.compounded_return
    assert net.ai.terminal_nav_paise == gross.ai.terminal_nav_paise - sum(costs)
    assert any(row.ai_model_cost_return > 0 for row in net.paired_returns)


def test_misaligned_dates_cost_grid_and_insufficient_sample_are_explicit():
    replay = _replay()
    tampered_ai = replay.ai.model_copy(update={
        "transitions": (
            replay.ai.transitions[0].model_copy(update={
                "state": replay.ai.transitions[0].state.model_copy(
                    update={"session": START - timedelta(days=1)}
                )
            }),
            *replay.ai.transitions[1:],
        )
    })
    hashes = {
        "baseline": replay.state_hashes["baseline"],
        "ai": canonical_hash(tampered_ai),
        "matched_ai": replay.state_hashes["matched_ai"],
    }
    chain = hashlib.sha256(
        json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    replay = replay.model_copy(update={
        "ai": tampered_ai,
        "state_hashes": {**hashes, "chain": chain},
    })
    result = evaluate_replay(
        replay,
        _protocol(replay),
        ai_cost_paise=(0,),
    )
    assert result.status == "NOT_ESTIMABLE"
    assert "misaligned_paired_dates" in result.blocking_reasons
    assert "model_cost_grid_misaligned" in result.blocking_reasons

    replay = _replay()
    protocol = _protocol(replay, minimum_sessions=23, block_size=23)
    result = evaluate_replay(replay, protocol)
    assert result.status == "INCONCLUSIVE"
    assert "insufficient_sessions" in result.blocking_reasons


def test_early_unsealing_protocol_mismatch_is_rejected():
    replay = _replay()
    protocol = _protocol(
        replay,
        starts_on=START + timedelta(days=1),
        ends_on=SESSIONS[-1],
    )
    result = evaluate_replay(replay, protocol)
    assert "replay_dates_do_not_match_frozen_protocol" in result.blocking_reasons


def test_interval_crossing_zero_is_inconclusive(monkeypatch):
    replay = _replay()
    monkeypatch.setattr(evaluate_module, "_bootstrap", lambda differences, protocol: (
        BootstrapSummary(
            method="paired_moving_block",
            seed=7,
            block_size=5,
            draws=100,
            point_estimate=Decimal("0.0001"),
            lower_95=Decimal("-0.0001"),
            upper_95=Decimal("0.0002"),
        )
    ))
    protocol = _protocol(replay)
    adverse = evaluate_replay(replay, protocol)
    assert adverse.status == "INCONCLUSIVE"
    assert not adverse.promotion_eligible


def test_cli_uses_frozen_hash_and_rejects_wrong_protocol(tmp_path):
    replay = _replay()
    replay_path = tmp_path / "replay.json"
    protocol_path = tmp_path / "protocol.json"
    replay_path.write_text(replay.model_dump_json())
    protocol_path.write_text(_protocol(replay).model_dump_json())
    output = tmp_path / "evaluation"

    run = CliRunner().invoke(app, [
        "swing", "evaluate",
        "--replay", str(replay_path),
        "--protocol", str(protocol_path),
        "--output-dir", str(output),
    ])
    assert run.exit_code == 0, run.output
    assert "POSITIVE_RESULT" in run.output

    wrong = _protocol(replay).model_copy(update={"frozen_replay_chain": "0" * 64})
    wrong_path = tmp_path / "wrong.json"
    wrong_path.write_text(wrong.model_dump_json())
    with pytest.raises(Exception, match="different replay hash"):
        load_protocol(wrong_path, replay)
