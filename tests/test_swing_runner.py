import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from typer.testing import CliRunner

from indian_equity_ai.cli import app
from indian_equity_ai.swing.contracts import (
    Candidate,
    Identity,
    OpenQuote,
    ReplayFixture,
    ReplayResult,
    ReplaySession,
    Review,
    RiskCandidate,
    RiskPolicy,
)
from indian_equity_ai.swing.replay_io import write_replay_result
from indian_equity_ai.swing.report import render_replay_report
from indian_equity_ai.swing.runner import (
    ReplayError,
    assert_hash_chain,
    load_replay_fixture,
    replay_fixture,
)

START = date(2025, 1, 2)
DAYS = tuple(START + timedelta(days=offset) for offset in range(11))


def _identity(symbol):
    return Identity(
        exchange="NSE",
        segment="CM",
        isin=f"INE-{symbol}",
        series="EQ",
        symbol=symbol,
        exchange_instrument_id=f"ID-{symbol}",
    )


def _candidate(symbol, snapshot_id, rank):
    candidate_id = f"candidate-{symbol}-{snapshot_id}"
    return Candidate(
        candidate_id=candidate_id,
        snapshot_id=snapshot_id,
        identity=_identity(symbol),
        prior_range_high_paise=9_900,
        raw_reference_close_paise=10_000,
        adjusted_close_paise=10_000,
        trailing_adjusted_closes_paise=(9_800, 9_900, 10_000),
        breakout_score=Decimal("0.010101"),
        trailing_turnover_inr=100_000_000,
        rank=rank,
        evidence_ids=(f"packet:{candidate_id}",),
    )


def _review(candidate, *, action="accept"):
    return Review(
        decision_id=f"decision-{candidate.candidate_id}",
        candidate_id=candidate.candidate_id,
        action=action,
        reason_codes=(
            "RANGE_BREAK_CONFIRMED" if action == "accept" else "WEAK_BREAKOUT_DISTANCE",
        ),
        thesis="Recorded fixture decision.",
        invalidation="A changed packet requires a new review.",
        packet_ids=(f"packet-{candidate.candidate_id}",),
        reviewer_revision="recorded-v1",
    )


def _quote(symbol, session, *, capacity=100, price=10_000):
    identity = _identity(symbol)
    return OpenQuote(
        identity=identity,
        observed_at=datetime(session.year, session.month, session.day, 9, 15, tzinfo=UTC),
        session=session,
        raw_open_paise=price,
        available_quantity=capacity,
        lot_size=1,
        tick_paise=1,
        entry_fee_paise=0,
        exit_fee_paise=0,
        tradability_status="verified",
        opening_capacity_status="verified",
        evidence_ids=(f"open:{session}:{symbol}",),
    )


def _fixture(*, reject_all=False):
    policy = RiskPolicy(
        schema_version=1,
        initial_cash_paise=1_000_000,
        new_position_nav_fraction=Decimal("0.10"),
        holding_sessions=5,
        settlement_sessions=1,
    )
    sessions = []
    for index, day in enumerate(DAYS):
        candidates = []
        if index == 0:
            candidates.append(RiskCandidate(
                candidate=_candidate("ALPHA", f"snapshot-{day}", 1),
                decision_id=f"decision-candidate-ALPHA-snapshot-{day}",
                decision_close_paise=10_000,
                lot_size=1,
            ))
        elif index == 2:
            candidates.append(RiskCandidate(
                candidate=_candidate("BETA", f"snapshot-{day}", 1),
                decision_id=f"decision-candidate-BETA-snapshot-{day}",
                decision_close_paise=10_000,
                lot_size=1,
            ))
        reviews = tuple(
            _review(row.candidate, action="reject" if reject_all else "accept")
            for row in candidates
        )
        quotes = []
        marks = {}
        if index == 1:
            quotes.append(_quote("ALPHA", day))
            marks["INE-ALPHA"] = 10_100
        if index == 2:
            marks["INE-ALPHA"] = 10_200
        if index == 3:
            quotes.append(_quote("BETA", day))
            marks.update({"INE-ALPHA": 10_300, "INE-BETA": 10_100})
        if index == 4:
            marks.update({"INE-ALPHA": 10_400, "INE-BETA": 10_200})
        if index == 5:
            marks.update({"INE-ALPHA": 10_500, "INE-BETA": 10_300})
        if index == 6:
            quotes.append(_quote("ALPHA", day, capacity=1))
            marks.update({"INE-ALPHA": 10_600, "INE-BETA": 10_400})
        if index == 7:
            quotes.extend([
                _quote("ALPHA", day),
                _quote("BETA", day, capacity=1),
            ])
            marks.update({"INE-BETA": 10_500})
        if index == 8:
            quotes.append(_quote("BETA", day))
        sessions.append(ReplaySession(
            session=day,
            next_session=day + timedelta(days=1),
            next_entry_exit_session=day + timedelta(days=6),
            candidates=tuple(candidates),
            ai_reviews=reviews,
            quotes=tuple(quotes),
            marks=marks,
        ))
    return ReplayFixture(
        schema_version=1,
        protocol_id="fixture-overlap-v1",
        policy=policy,
        sessions=tuple(sessions),
    )


def test_eight_plus_session_replay_has_overlap_no_trade_and_exit_retry():
    result = replay_fixture(_fixture())

    assert result.run_status == "REPLAY_COMPLETE"
    assert len(result.sessions) >= 8
    baseline = result.baseline
    assert any(len(transition.state.positions) == 2 for transition in baseline.transitions)
    assert any(
        not transition.events for transition in baseline.transitions[4:6]
    )
    assert any(
        any(event.event.event_type == "non_fill" and event.disposition == "pending"
            for event in transition.events)
        for transition in baseline.transitions
    )
    assert baseline.final_state.positions == ()
    assert baseline.final_state.receivables == ()
    assert_hash_chain(result)


def test_accept_all_books_are_economically_identical():
    result = replay_fixture(_fixture())

    assert result.baseline.final_state.available_cash_paise == (
        result.ai.final_state.available_cash_paise
    )
    assert result.baseline.final_state.available_cash_paise == (
        result.matched_ai.final_state.available_cash_paise
    )
    assert result.baseline.final_state.receivables == result.ai.final_state.receivables
    assert result.baseline.final_state.positions == result.ai.final_state.positions
    for baseline, ai in zip(
        result.baseline.transitions, result.ai.transitions, strict=True
    ):
        assert baseline.nav_paise == ai.nav_paise


def test_reject_all_leaves_flat_ai_book_in_cash():
    result = replay_fixture(_fixture(reject_all=True))

    assert all(not transition.state.positions for transition in result.ai.transitions)
    assert all(not transition.events for transition in result.ai.transitions)
    assert all(not transition.events for transition in result.matched_ai.transitions)
    assert result.ai.final_state.available_cash_paise == (
        result.policy.initial_cash_paise
    )
    assert result.matched_ai.final_state.available_cash_paise == (
        result.policy.initial_cash_paise
    )
    assert any(transition.events for transition in result.baseline.transitions)
    assert result.baseline.final_state.available_cash_paise == result.policy.initial_cash_paise


def test_replay_report_answers_decision_and_change_questions():
    result = replay_fixture(_fixture())
    report = render_replay_report(result)

    assert "# Swing Daily Replay Journal" in report
    assert "Why this trade?" in report
    assert "What changed since yesterday?" in report
    assert "decision-candidate-ALPHA" in report
    assert "no new entry intent" in report


def test_crash_before_publish_rerun_and_existing_destination(tmp_path):
    fixture = _fixture()
    fixture_path = tmp_path / "fixture.json"
    fixture_path.write_text(fixture.model_dump_json())
    result = replay_fixture(fixture)
    output = tmp_path / "output"

    with pytest.raises(ReplayError, match="Injected crash"):
        write_replay_result(
            result, fixture_path, output, fail_before_publish=True
        )
    assert not output.exists()
    report = write_replay_result(result, fixture_path, output)
    assert report.exists()
    first = (output / "replay.json").read_bytes()
    write_replay_result(result, fixture_path, tmp_path / "output-two")
    assert first == (tmp_path / "output-two" / "replay.json").read_bytes()
    with pytest.raises(ReplayError, match="already exists"):
        write_replay_result(result, fixture_path, output)


def test_broken_hash_chain_and_skipped_session_are_refused(tmp_path):
    fixture = _fixture()
    result = replay_fixture(fixture)
    broken = ReplayResult.model_validate(
        result.model_dump() | {"state_hashes": {**result.state_hashes, "ai": "0" * 64}}
    )
    with pytest.raises(ReplayError, match="AI replay state hash"):
        assert_hash_chain(broken)

    payload = fixture.model_dump()
    sessions = list(payload["sessions"])
    sessions[1]["session"] = sessions[1]["session"] + timedelta(days=1)
    skipped = ReplayFixture.model_validate(payload | {"sessions": tuple(sessions)})
    with pytest.raises(ReplayError, match="Skipped session chain"):
        replay_fixture(skipped)


def test_replay_cli_fixture_and_recorded_only_rule(tmp_path):
    fixture = _fixture()
    fixture_path = tmp_path / "fixture.json"
    fixture_path.write_text(fixture.model_dump_json())
    output = tmp_path / "replay"
    runner = CliRunner()

    run = runner.invoke(app, [
        "swing", "replay",
        "--fixture", str(fixture_path),
        "--reviewer", "recorded",
        "--output-dir", str(output),
    ])
    assert run.exit_code == 0, run.output
    assert "REPLAY_COMPLETE" in run.output
    assert json.loads((output / "manifest.json").read_text())["status"] == (
        "REPLAY_COMPLETE"
    )

    invalid = runner.invoke(app, [
        "swing", "replay",
        "--fixture", str(fixture_path),
        "--reviewer", "model",
        "--output-dir", str(tmp_path / "invalid"),
    ])
    assert invalid.exit_code == 1
    assert "Only the offline" in invalid.output


def test_fixture_extra_fields_are_rejected(tmp_path):
    payload = json.loads(_fixture().model_dump_json())
    payload["unexpected"] = True
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(ReplayError, match="Extra inputs are not permitted"):
        load_replay_fixture(path)
