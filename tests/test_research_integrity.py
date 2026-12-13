import json
from datetime import date

import polars as pl

from indian_equity_ai.data_quality.research_integrity import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_WARNINGS,
    GateCheck,
    _action_boundary_check,
    _verdict,
    run_research_integrity_gate,
)


def test_verdict_is_fail_closed_and_warning_aware():
    passed = GateCheck("passed", True, "ok", {})
    warning = GateCheck("warning", True, "known", {}, warning=True)
    failed = GateCheck("failed", False, "bad", {})

    assert _verdict([passed]) == VERDICT_PASS
    assert _verdict([passed, warning]) == VERDICT_WARNINGS
    assert _verdict([warning, failed]) == VERDICT_FAIL


def test_action_boundary_requires_applied_pre_event_factor():
    frame = pl.DataFrame(
        {
            "date": [date(2025, 12, 18), date(2025, 12, 22)],
            "symbol": ["KMEW", "KMEW"],
            "adjustment_factor": [0.5, 1.0],
            "applied_action_ids": ["event-1", ""],
        }
    )
    summary = {
        "adjustment_evidence": {
            "valid": True,
            "max_absolute_recomputation_error": 0.0,
        }
    }

    check = _action_boundary_check(frame, summary)

    assert check.passed
    assert check.evidence["dates"] == ["2025-12-18"]
    assert check.evidence["factors"] == [0.5]


def test_action_boundary_rejects_an_unadjusted_applied_event():
    frame = pl.DataFrame(
        {
            "date": [date(2025, 12, 18)],
            "symbol": ["KMEW"],
            "adjustment_factor": [1.0],
            "applied_action_ids": ["event-1"],
        }
    )

    check = _action_boundary_check(
        frame,
        {"adjustment_evidence": {"valid": True}},
    )

    assert not check.passed


def test_gate_writes_failure_report_without_overwriting_inputs(tmp_path, monkeypatch):
    status = tmp_path / "status.csv"
    actions = tmp_path / "actions.csv"
    resolutions = tmp_path / "resolutions.csv"
    for path in (status, actions, resolutions):
        path.write_text(path.name + "\n")
    original = {path: path.read_bytes() for path in (status, actions, resolutions)}
    passing = GateCheck("mock", True, "ok", {})
    failing = GateCheck("research_input_rebuild", False, "bad data", {})

    monkeypatch.setattr(
        "indian_equity_ai.data_quality.research_integrity._command_check",
        lambda *args, **kwargs: passing,
    )
    monkeypatch.setattr(
        "indian_equity_ai.data_quality.research_integrity._quality_check",
        lambda *args, **kwargs: (passing, {}),
    )
    monkeypatch.setattr(
        "indian_equity_ai.data_quality.research_integrity._research_input_check",
        lambda *args, **kwargs: (failing, {}, None),
    )
    monkeypatch.setattr(
        "indian_equity_ai.data_quality.research_integrity._repeatability_check",
        lambda *args, **kwargs: passing,
    )
    monkeypatch.setattr(
        "indian_equity_ai.data_quality.research_integrity._action_boundary_check",
        lambda *args, **kwargs: passing,
    )
    monkeypatch.setattr(
        "indian_equity_ai.data_quality.research_integrity._comparison_check",
        lambda *args, **kwargs: passing,
    )

    result = run_research_integrity_gate(
        status_path=status,
        actions_path=actions,
        resolutions_path=resolutions,
        data_dir=tmp_path / "raw",
        archive_dir=tmp_path / "archive",
        output_dir=tmp_path / "report",
    )

    stored = json.loads((tmp_path / "report" / "summary.json").read_text())
    assert result["verdict"] == VERDICT_FAIL
    assert stored["failed_checks"] == ["research_input_rebuild"]
    assert all(path.read_bytes() == contents for path, contents in original.items())
