from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from test_swing_runner import _fixture
from typer.testing import CliRunner

from indian_equity_ai.cli import app
from indian_equity_ai.swing.contracts import EvaluationProtocol, PaperApproval, canonical_hash
from indian_equity_ai.swing.evaluate import evaluate_replay
from indian_equity_ai.swing.paper import (
    PaperOperationError,
    latest_paper_run,
    run_paper_day,
)
from indian_equity_ai.swing.runner import replay_fixture


def _inputs(tmp_path):
    fixture = _fixture()
    fixture_path = tmp_path / "fixture.json"
    fixture_path.write_text(fixture.model_dump_json())
    replay = replay_fixture(fixture)
    protocol = EvaluationProtocol(
        schema_version=1,
        protocol_id=fixture.protocol_id,
        starts_on=replay.sessions[0],
        ends_on=replay.sessions[-1],
        minimum_sessions=2,
        minimum_distinct_decisions=1,
        minimum_closed_trades=1,
        block_size=2,
        bootstrap_draws=100,
        maximum_drawdown=Decimal("0.20"),
        adverse_cost_bps=0,
        frozen_replay_chain=replay.state_hashes["chain"],
    )
    evaluation = evaluate_replay(replay, protocol).model_copy(update={
        "status": "POSITIVE_RESULT",
        "promotion_eligible": True,
        "blocking_reasons": (),
    })
    evaluation = evaluation.model_copy(update={"protocol_hash": canonical_hash(protocol)})
    evaluation_path = tmp_path / "evaluation.json"
    evaluation_path.write_text(evaluation.model_dump_json())
    protocol_path = tmp_path / "protocol.json"
    protocol_path.write_text(protocol.model_dump_json())
    approval = PaperApproval(
        schema_version=1,
        approval_id="ST-D1-approved-v1",
        approved_by="owner-fixture",
        approved_on=replay.sessions[0],
        mode="paper",
        protocol_hash=canonical_hash(protocol),
        evaluation_hash=canonical_hash(evaluation),
        replay_chain=replay.state_hashes["chain"],
        manual_entry_pause_required=True,
        expires_on=replay.sessions[-1],
    )
    approval_path = tmp_path / "approval.json"
    approval_path.write_text(approval.model_dump_json())
    return (
        fixture,
        fixture_path,
        evaluation_path,
        protocol_path,
        approval_path,
        replay,
    )


def test_paper_daily_requires_explicit_positive_approval(tmp_path):
    fixture, fixture_path, evaluation_path, protocol_path, approval_path, _ = _inputs(tmp_path)
    state_dir = tmp_path / "state"
    run = run_paper_day(
        fixture_path,
        evaluation_path,
        protocol_path,
        approval_path,
        state_dir,
        fixture.sessions[0].session,
    )
    assert run.run_status == "PAPER_PAUSED"
    assert run.mode == "paper"
    assert run.last_complete_session == fixture.sessions[0].session
    assert run.exceptions == (
        "MANUAL_ENTRY_PAUSE: reconcile and authorize entries outside this command",
    )
    assert latest_paper_run(state_dir).paper_chain == run.paper_chain

    invalid = tmp_path / "invalid-evaluation.json"
    invalid.write_text(
        evaluation_path.read_text().replace(
            '"promotion_eligible":true', '"promotion_eligible":false'
        )
    )
    with pytest.raises(PaperOperationError, match="positive paper promotion"):
        run_paper_day(
            fixture_path,
            invalid,
            protocol_path,
            approval_path,
            tmp_path / "blocked",
            fixture.sessions[0].session,
        )


def test_paper_reuses_same_runner_and_reconciles_next_session(tmp_path):
    fixture, fixture_path, evaluation_path, protocol_path, approval_path, _ = _inputs(tmp_path)
    state_dir = tmp_path / "state"
    first = run_paper_day(
        fixture_path,
        evaluation_path,
        protocol_path,
        approval_path,
        state_dir,
        fixture.sessions[0].session,
    )
    second = run_paper_day(
        fixture_path,
        evaluation_path,
        protocol_path,
        approval_path,
        state_dir,
        fixture.sessions[1].session,
    )
    assert second.previous_paper_chain == first.paper_chain
    assert second.replay.baseline.transitions[0].state == first.replay.baseline.final_state
    assert second.replay.ai.transitions[0].state == first.replay.ai.final_state


def test_stale_input_writer_lock_duplicate_session_and_corrupt_state_block(tmp_path):
    fixture, fixture_path, evaluation_path, protocol_path, approval_path, _ = _inputs(tmp_path)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    lock = state_dir / ".writer.lock"
    lock.mkdir()
    with pytest.raises(PaperOperationError, match="stale lock"):
        run_paper_day(
            fixture_path,
            evaluation_path,
            protocol_path,
            approval_path,
            state_dir,
            fixture.sessions[0].session,
        )
    lock.rmdir()
    run = run_paper_day(
        fixture_path,
        evaluation_path,
        protocol_path,
        approval_path,
        state_dir,
        fixture.sessions[0].session,
    )
    with pytest.raises(PaperOperationError, match="not strictly later"):
        run_paper_day(
            fixture_path,
            evaluation_path,
            protocol_path,
            approval_path,
            state_dir,
            fixture.sessions[0].session,
        )
    paper_run = state_dir / "paper" / run.as_of.isoformat() / "paper-run.json"
    paper_run.write_text("{}")
    with pytest.raises(PaperOperationError, match="Corrupt paper output hash|cannot parse|Cannot load"):
        latest_paper_run(state_dir)


def test_missed_schedule_and_unapproved_fixture_are_refused(tmp_path):
    fixture, fixture_path, evaluation_path, protocol_path, approval_path, _ = _inputs(tmp_path)
    missing = tmp_path / "missing.json"
    missing.write_text(fixture.model_copy(update={
        "protocol_id": "different-protocol",
    }).model_dump_json())
    with pytest.raises(PaperOperationError, match="approved protocol differ"):
        run_paper_day(
            missing,
            evaluation_path,
            protocol_path,
            approval_path,
            tmp_path / "state",
            fixture.sessions[0].session,
        )
    approval = PaperApproval.model_validate_json(approval_path.read_text()).model_copy(
        update={"expires_on": None}
    )
    approval_path.write_text(approval.model_dump_json())
    with pytest.raises(PaperOperationError, match="exactly one session"):
        run_paper_day(
            fixture_path,
            evaluation_path,
            protocol_path,
            approval_path,
            tmp_path / "state2",
            fixture.sessions[0].session + timedelta(days=20),
        )


def test_status_and_daily_cli_are_read_only_and_paper_only(tmp_path):
    fixture, fixture_path, evaluation_path, protocol_path, approval_path, _ = _inputs(tmp_path)
    state_dir = tmp_path / "state"
    runner = CliRunner()
    run = runner.invoke(app, [
        "swing", "daily",
        "--mode", "paper",
        "--as-of", fixture.sessions[0].session.isoformat(),
        "--fixture", str(fixture_path),
        "--evaluation", str(evaluation_path),
        "--protocol", str(protocol_path),
        "--approval", str(approval_path),
        "--state-dir", str(state_dir),
    ])
    assert run.exit_code == 0, run.output
    assert "PAPER_PAUSED" in run.output
    status = runner.invoke(app, [
        "swing", "status", "--state-dir", str(state_dir),
    ])
    assert status.exit_code == 0, status.output
    assert "Recovery" in status.output
    live = runner.invoke(app, [
        "swing", "daily",
        "--mode", "live",
        "--as-of", fixture.sessions[0].session.isoformat(),
        "--fixture", str(fixture_path),
        "--evaluation", str(evaluation_path),
        "--protocol", str(protocol_path),
        "--approval", str(approval_path),
        "--state-dir", str(tmp_path / "live"),
    ])
    assert live.exit_code == 1
    assert "live operation is unavailable" in live.output


def test_paper_module_has_no_network_or_order_routing_imports():
    source = (
        Path(__file__).parents[1] / "src" / "indian_equity_ai" / "swing" / "paper.py"
    ).read_text()
    assert "httpx" not in source
    assert "requests" not in source
    assert "place_order" not in source
    assert "broker_client" not in source
