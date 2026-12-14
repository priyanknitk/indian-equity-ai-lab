import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from indian_equity_ai.cli import app
from indian_equity_ai.swing.cli import DEFAULT_FIXTURE
from indian_equity_ai.swing.contracts import Candidate
from indian_equity_ai.swing.daily import (
    DemoInputError,
    build_demo_report,
    load_demo_input,
    render_daily_report,
)

FIXTURES = Path(__file__).with_name("fixtures")


def test_demo_matches_hand_written_golden_report():
    report = build_demo_report(load_demo_input(DEFAULT_FIXTURE))

    assert report.run_status == "DEMO_SCRIPTED"
    assert report.coverage_funnel == {
        "shortlisted": 2,
        "reviewed": 2,
        "accepted": 1,
        "rejected": 1,
        "prior_positions": 1,
        "due_exits": 1,
    }
    assert [row.review.action for row in report.ranked_reviews] == ["accept", "reject"]
    assert len(report.events) == len(report.intents) == 0
    assert render_daily_report(report) == (FIXTURES / "swing_demo_report.md").read_text(
        encoding="utf-8"
    )


def test_fresh_cli_runs_have_identical_outputs(tmp_path):
    runner = CliRunner()
    outputs = [tmp_path / "one", tmp_path / "two"]

    for output in outputs:
        run = runner.invoke(app, ["swing", "demo", "--output-dir", str(output)])
        assert run.exit_code == 0, run.output
        assert "DEMO / SCRIPTED" in run.output

    assert (outputs[0] / "report.md").read_bytes() == (outputs[1] / "report.md").read_bytes()
    assert (outputs[0] / "manifest.json").read_bytes() == (
        outputs[1] / "manifest.json"
    ).read_bytes()
    manifest = json.loads((outputs[0] / "manifest.json").read_text())
    assert set(manifest["decision_hashes"]) == {
        "decision-alpha-2025-01-10",
        "decision-beta-2025-01-10",
    }


def test_empty_fixture_is_a_valid_no_candidate_result(tmp_path):
    fixture = FIXTURES / "swing_demo_empty.json"
    report = build_demo_report(load_demo_input(fixture))

    assert report.run_status == "DEMO_SCRIPTED"
    assert report.coverage_funnel["shortlisted"] == 0
    assert report.ranked_reviews == ()
    run = CliRunner().invoke(
        app,
        ["swing", "demo", "--fixture", str(fixture), "--output-dir", str(tmp_path / "empty")],
    )
    assert run.exit_code == 0, run.output


def test_missing_input_or_review_blocks_with_nonzero_exit(tmp_path):
    blocked = FIXTURES / "swing_demo_blocked.json"
    runner = CliRunner()

    missing = runner.invoke(
        app, ["swing", "demo", "--fixture", str(tmp_path / "missing.json"),
              "--output-dir", str(tmp_path / "missing")]
    )
    incomplete = runner.invoke(
        app, ["swing", "demo", "--fixture", str(blocked),
              "--output-dir", str(tmp_path / "blocked")]
    )

    assert missing.exit_code == 1
    assert "Swing demo blocked" in missing.output
    assert incomplete.exit_code == 1
    assert "Scripted reviews must match" in incomplete.output
    assert not (tmp_path / "blocked").exists()


def test_contracts_reject_extra_fields_and_invented_evidence(tmp_path):
    payload = json.loads(DEFAULT_FIXTURE.read_text())
    payload["candidates"][0]["surprise"] = "forbidden"
    path = tmp_path / "extra.json"
    path.write_text(json.dumps(payload))

    with pytest.raises(DemoInputError, match="Extra inputs are not permitted"):
        load_demo_input(path)

    valid = load_demo_input(DEFAULT_FIXTURE)
    altered_review = valid.reviews[0].model_copy(
        update={"packet_ids": ("packet-not-in-candidate",)}
    )
    with pytest.raises(DemoInputError, match="outside its candidate packet"):
        build_demo_report(
            valid.model_copy(update={"reviews": (altered_review, valid.reviews[1])})
        )


def test_candidate_schema_is_strict():
    candidate = json.loads(DEFAULT_FIXTURE.read_text())["candidates"][0]

    with pytest.raises(ValidationError):
        Candidate.model_validate({**candidate, "unexpected": True})
