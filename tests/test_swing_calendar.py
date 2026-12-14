import json
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indian_equity_ai.cli import app
from indian_equity_ai.reference.swing_calendar import audit_swing_calendar

FRIDAY = date(2025, 1, 31)
MONDAY = date(2025, 2, 3)
HEADER = "date,kind,open_at,close_at,cutoff_at,source_ref\n"
CALENDAR = (
    "2025-01-31,regular,2025-01-31T09:15+05:30,2025-01-31T15:30+05:30,"
    "2025-01-31T20:00+05:30,fixture:regular\n"
    "2025-02-01,special,2025-02-01T09:15+05:30,2025-02-01T15:30+05:30,"
    "2025-02-01T20:00+05:30,fixture:special\n"
    "2025-02-02,closed,,,,fixture:closure\n"
    "2025-02-03,regular,2025-02-03T09:15+05:30,2025-02-03T15:30+05:30,"
    "2025-02-03T20:00+05:30,fixture:regular\n"
)


def _partition(root: Path, day: str, provider: str = "nse_cm_all_series") -> None:
    path = root / f"provider={provider}" / "interval=1d" / f"year={day[:4]}"
    path.mkdir(exist_ok=True, parents=True)
    # Partition contents and instrument rows are out of scope.
    (path / f"date={day}.parquet").touch()


def _calendar(root: Path, contents: str = CALENDAR) -> Path:
    path = root / "calendar.csv"
    path.write_text(HEADER + contents, encoding="utf-8")
    return path


def test_special_session_remains_successor_when_partition_missing(tmp_path):
    calendar = _calendar(tmp_path)
    for day in ("2025-01-31", "2025-02-02", "2025-02-03"):
        _partition(tmp_path, day)
    _partition(tmp_path, "2025-02-01", provider="tejhq")

    result = audit_swing_calendar(tmp_path, FRIDAY, MONDAY, calendar)
    friday, saturday, sunday, monday = result["days"]
    assert result["verdict"] == "BLOCKED_NO_ESTIMATE"
    assert result["expected_sessions"] == 3
    assert friday["next_scheduled_session_in_range"] == "2025-02-01"
    assert saturday["calendar_status"] == "missing_partition"
    assert saturday["next_scheduled_session_in_range"] == "2025-02-03"
    assert sunday["calendar_status"] == "unexpected_partition"
    assert monday["cutoff_utc"] == "2025-02-03T14:30:00+00:00"


def test_gap_breaks_successor_and_makes_denominator_unknown(tmp_path):
    calendar = _calendar(tmp_path, CALENDAR.replace("2025-02-02,closed,,,,fixture:closure\n", ""))
    _partition(tmp_path, "2025-02-02")

    result = audit_swing_calendar(tmp_path, FRIDAY, MONDAY, calendar)
    assert result["expected_sessions"] is None
    assert result["documented_sessions"] == 3
    assert result["days"][1]["next_scheduled_session_in_range"] is None
    assert result["days"][2]["calendar_status"] == "calendar_gap"
    assert result["observed_partitions"] == 1


def test_missing_cutoff_is_not_implicitly_filled(tmp_path):
    calendar = _calendar(tmp_path, CALENDAR.replace("2025-02-01T20:00+05:30", ""))
    for day in ("2025-01-31", "2025-02-01", "2025-02-03"):
        _partition(tmp_path, day)
    result = audit_swing_calendar(tmp_path, FRIDAY, MONDAY, calendar)
    assert result["days"][1]["calendar_status"] == "matched_session"
    assert result["days"][1]["cutoff_status"] == "cutoff_unset"
    assert result["blocking_reasons"] == ["cutoff_unset"]


@pytest.mark.parametrize(
    ("replacement", "error"),
    [
        ("2025-02-01T20:00Z", "Asia/Kolkata"),
        ("2025-02-02T00:05+05:30", "Asia/Kolkata"),
        ("2025-02-01T15:30+05:30", "after close_at"),
        ("2025-02-01T20:00", "Asia/Kolkata"),
    ],
)
def test_invalid_cutoffs_are_rejected(tmp_path, replacement, error):
    calendar = _calendar(tmp_path, CALENDAR.replace("2025-02-01T20:00+05:30", replacement))
    with pytest.raises(ValueError, match=f"Calendar line 3: .*{error}"):
        audit_swing_calendar(tmp_path, FRIDAY, MONDAY, calendar)


def test_cli_blocked_report_and_pinned_replay(tmp_path):
    for day in ("2025-01-31", "2025-02-01", "2025-02-03"):
        _partition(tmp_path, day)
    calendar = _calendar(tmp_path)
    args = [
        "audit-swing-calendar", "--start", FRIDAY.isoformat(), "--end", MONDAY.isoformat(),
        "--data-dir", str(tmp_path),
    ]
    runner = CliRunner()
    blocked = tmp_path / "blocked.json"
    run = runner.invoke(app, [*args, "--output-file", str(blocked)])
    assert run.exit_code == 1
    report = json.loads(blocked.read_text())
    assert report["verdict"] == "BLOCKED_NO_ESTIMATE"
    assert report["expected_sessions"] is None
    assert report["observed_partitions"] == 3
    assert report["calendar_sha256"] is None

    first, second = tmp_path / "first.json", tmp_path / "second.json"
    args += ["--calendar-file", str(calendar)]
    for output in (first, second):
        run = runner.invoke(app, [*args, "--output-file", str(output)])
        assert run.exit_code == 0, run.output
    original = first.read_bytes()
    assert original == second.read_bytes()
    assert json.loads(original)["verdict"] == "CALENDAR_MATCHED"
    run = runner.invoke(app, [*args, "--output-file", str(first)])
    assert run.exit_code == 2
    assert first.read_bytes() == original


def test_calendar_notice_spec_compiles_special_sessions_holidays_and_amendments(tmp_path):
    spec = {
        "schema_version": 1,
        "timezone": "Asia/Kolkata",
        "start": "2026-01-01",
        "end": "2026-02-02",
        "regular_open": "09:15:00",
        "regular_close": "15:30:00",
        "regular_cutoff": "20:00:00",
        "regular_source_ref": "fixture:regular-hours-2026",
        "closed_weekdays": ["saturday", "sunday"],
        "closed_weekdays_source_ref": "fixture:weekend-closure-2026",
        "holidays": [
            {"date": "2026-01-26", "source_ref": "fixture:republic-day"},
        ],
        "special_sessions": [
            {
                "date": "2026-02-01",
                "open_at": "2026-02-01T09:15:00+05:30",
                "close_at": "2026-02-01T15:30:00+05:30",
                "cutoff_at": None,
                "source_ref": "fixture:budget-day-sunday",
            },
        ],
        "amendments": [
            {
                "date": "2026-01-15",
                "kind": "closed",
                "source_ref": "fixture:emergency-holiday-amendment",
            },
        ],
    }
    spec_path = tmp_path / "notice-spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    out = tmp_path / "compiled.csv"

    runner = CliRunner()
    run = runner.invoke(app, [
        "swing", "calendar-build",
        "--spec", str(spec_path),
        "--min-sessions", "22",
        "--output-file", str(out),
    ])
    assert run.exit_code == 0, run.output
    assert "sessions=22" in run.output

    # Refuses silent overwrite and rejects unset special-session cutoff when --require-cutoffs set.
    overwrite = runner.invoke(app, [
        "swing", "calendar-build", "--spec", str(spec_path), "--output-file", str(out),
    ])
    assert overwrite.exit_code == 1
    strict_cutoffs = runner.invoke(app, [
        "swing", "calendar-build",
        "--spec", str(spec_path),
        "--require-cutoffs",
        "--output-file", str(tmp_path / "strict.csv"),
    ])
    assert strict_cutoffs.exit_code == 1
    assert "2026-02-01" in strict_cutoffs.output

    # Apply an explicit amendment CSV supplying the special session's cutoff.
    amend = _calendar(
        tmp_path,
        "2026-02-01,special,2026-02-01T09:15:00+05:30,2026-02-01T15:30:00+05:30,"
        "2026-02-01T20:00:00+05:30,fixture:budget-day-cutoff-amendment\n",
    )
    amended = tmp_path / "amended.csv"
    run2 = runner.invoke(app, [
        "swing", "calendar-build",
        "--base", str(out),
        "--amendment", str(amend),
        "--require-cutoffs",
        "--min-sessions", "22",
        "--output-file", str(amended),
    ])
    assert run2.exit_code == 0, run2.output

    # Reject colliding holiday + special session without an amendment.
    colliding = dict(spec)
    colliding["holidays"] = [
        {"date": "2026-02-01", "source_ref": "fixture:clash"},
    ]
    bad_spec = tmp_path / "bad-spec.json"
    bad_spec.write_text(json.dumps(colliding), encoding="utf-8")
    clash = runner.invoke(app, [
        "swing", "calendar-build",
        "--spec", str(bad_spec),
        "--output-file", str(tmp_path / "clash.csv"),
    ])
    assert clash.exit_code == 1
    assert "amendments" in clash.output


def test_calendar_compose_rejects_overlap_and_civil_date_gaps(tmp_path):
    part1 = tmp_path / "part1.csv"
    part1.write_text(
        HEADER
        + "2025-01-31,regular,2025-01-31T09:15+05:30,2025-01-31T15:30+05:30,"
        "2025-01-31T20:00+05:30,fixture:p1\n",
        encoding="utf-8",
    )
    part2 = tmp_path / "part2.csv"
    part2.write_text(
        HEADER
        + "2025-02-02,closed,,,,fixture:p2\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    gap_run = runner.invoke(app, [
        "swing", "calendar-build",
        "--base", str(part1),
        "--base", str(part2),
        "--output-file", str(tmp_path / "gap.csv"),
    ])
    assert gap_run.exit_code == 1
    assert "2025-02-01" in gap_run.output

    overlap_run = runner.invoke(app, [
        "swing", "calendar-build",
        "--base", str(part1),
        "--base", str(part1),
        "--output-file", str(tmp_path / "overlap.csv"),
    ])
    assert overlap_run.exit_code == 1
    assert "Overlapping" in overlap_run.output
