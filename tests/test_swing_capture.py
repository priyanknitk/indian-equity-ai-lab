"""Tests for append-only prospective capture receipts and 21-session prospective scans."""

import csv
import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from typer.testing import CliRunner

from indian_equity_ai.cli import app
from indian_equity_ai.reference.swing_calendar import (
    compile_swing_calendar_spec,
    write_swing_calendar,
)
from indian_equity_ai.reference.swing_capture import (
    MANIFEST_FILENAME,
    RECEIPTS_FILENAME,
    CaptureError,
    capture_evidence_artifact,
    verify_capture_store,
)
from indian_equity_ai.reference.swing_instrument_class import import_instrument_class_export
from indian_equity_ai.reference.swing_versions import load_evidence_versions


def _make_22_session_calendar(root: Path) -> tuple[Path, list[date], date]:
    spec = {
        "schema_version": 1,
        "timezone": "Asia/Kolkata",
        "start": "2026-01-01",
        "end": "2026-02-02",
        "regular_open": "09:15:00",
        "regular_close": "15:30:00",
        "regular_cutoff": "20:00:00",
        "regular_source_ref": "fixture:nse-calendar-2026",
        "closed_weekdays": ["saturday", "sunday"],
        "closed_weekdays_source_ref": "fixture:nse-weekends-2026",
        "holidays": [
            {"date": "2026-01-26", "source_ref": "fixture:republic-day"},
        ],
        "special_sessions": [],
        "amendments": [],
    }
    spec_path = root / "cal-spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    cal = compile_swing_calendar_spec(spec_path)
    cal_path = root / "calendar.csv"
    write_swing_calendar(cal, cal_path)
    sessions = sorted(day for day, row in cal.items() if row.kind in {"regular", "special"})
    assert len(sessions) == 22
    return cal_path, sessions[:21], sessions[21]


def _write_partition(data_dir: Path, day: date, as_of: date) -> Path:
    path = (
        data_dir
        / "provider=nse_cm_all_series"
        / "interval=1d"
        / f"year={day.year}"
        / f"date={day.isoformat()}.parquet"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for idx, (sym, isin, inst_id) in enumerate(
        [
            ("ALPHA", "INE000000001", "100001"),
            ("BETAETF", "INE000000002", "100002"),
            ("GAMMA", "INE000000003", "100003"),
        ],
        start=1,
    ):
        close = 105.0 if day == as_of and sym in {"ALPHA", "BETAETF"} else 100.0
        rows.append({
            "date": day,
            "symbol": sym,
            "series": "EQ",
            "isin": isin,
            "exchange_instrument_id": inst_id,
            "open": 99.0,
            "high": close,
            "low": 98.0,
            "close": close,
            "volume": 2_000,
            "turnover": 150_000_000.0,
            "source_row_sha256": hashlib.sha256(f"{day}|{sym}|{idx}".encode()).hexdigest(),
        })
    pl.DataFrame(rows).write_parquet(path)
    return path


def test_append_only_capture_hash_chain_revisions_and_tamper_detection(tmp_path):
    store = tmp_path / "capture"
    v1 = tmp_path / "mii_v1.csv"
    v1.write_text("col\nv1\n", encoding="utf-8")
    v2 = tmp_path / "mii_v2.csv"
    v2.write_text("col\nv2\n", encoding="utf-8")

    # 1. Naive capture timestamp fails closed.
    with pytest.raises(CaptureError, match="timezone offset"):
        capture_evidence_artifact(
            store,
            v1,
            kind="mii",
            session=date(2026, 1, 2),
            source="fixture:nse-mii",
            captured_at=datetime(2026, 1, 2, 18, 30),
        )

    # 2. Half-supplied publication proof fails closed (never invents missing half).
    with pytest.raises(CaptureError, match="both be supplied"):
        capture_evidence_artifact(
            store,
            v1,
            kind="mii",
            session=date(2026, 1, 2),
            source="fixture:nse-mii",
            captured_at=datetime.fromisoformat("2026-01-02T18:30:00+05:30"),
            publication_at=datetime.fromisoformat("2026-01-02T18:00:00+05:30"),
        )

    # 3. Empty 0-byte artifact fails closed.
    empty = tmp_path / "empty.csv"
    empty.write_bytes(b"")
    with pytest.raises(CaptureError, match="0-byte"):
        capture_evidence_artifact(
            store,
            empty,
            kind="mii",
            session=date(2026, 1, 2),
            source="fixture:nse-mii",
            captured_at=datetime.fromisoformat("2026-01-02T18:30:00+05:30"),
        )

    # 4. Append v1 without publication proof (publication stays None, never invented).
    res1 = capture_evidence_artifact(
        store,
        v1,
        kind="mii",
        session=date(2026, 1, 2),
        source="fixture:nse-mii",
        captured_at=datetime.fromisoformat("2026-01-02T18:30:00+05:30"),
        schema_version_ref="mii-v1",
        license_ref="license-001",
    )
    assert res1.record.sequence == 1
    assert res1.record.previous_receipt_hash is None
    assert res1.record.publication is None
    assert res1.artifact_path.read_bytes() == v1.read_bytes()

    # 5. Duplicate capture of same bytes for same (kind, session) fails closed.
    with pytest.raises(CaptureError, match="already captured"):
        capture_evidence_artifact(
            store,
            v1,
            kind="mii",
            session=date(2026, 1, 2),
            source="fixture:nse-mii",
            captured_at=datetime.fromisoformat("2026-01-02T18:35:00+05:30"),
        )

    # 6. Cross-source supersedes fails closed.
    with pytest.raises(CaptureError, match="cross-source"):
        capture_evidence_artifact(
            store,
            v2,
            kind="mii",
            session=date(2026, 1, 2),
            source="fixture:other-source",
            captured_at=datetime.fromisoformat("2026-01-02T19:00:00+05:30"),
            supersedes=res1.record.sha256,
        )

    # 7. Valid same-source supersedes with explicit publication proof succeeds and chains.
    res2 = capture_evidence_artifact(
        store,
        v2,
        kind="mii",
        session=date(2026, 1, 2),
        source="fixture:nse-mii",
        captured_at=datetime.fromisoformat("2026-01-02T19:00:00+05:30"),
        publication_at=datetime.fromisoformat("2026-01-02T18:55:00+05:30"),
        publication_ref="fixture:nse-reissue-002",
        supersedes=res1.record.sha256,
    )
    assert res2.record.sequence == 2
    assert res2.record.previous_receipt_hash == res1.record.receipt_hash
    assert res2.record.publication is not None
    assert res2.record.publication.ref == "fixture:nse-reissue-002"

    summary = verify_capture_store(store)
    assert summary.receipt_count == 2
    assert summary.head_receipt_hash == res2.record.receipt_hash
    _, groups = load_evidence_versions(store / MANIFEST_FILENAME)
    assert len(groups["mii", date(2026, 1, 2)]) == 2

    # 8. Tampering an artifact byte causes verify_capture_store to fail closed.
    original_bytes = res1.artifact_path.read_bytes()
    res1.artifact_path.write_bytes(original_bytes + b"tampered")
    with pytest.raises(CaptureError, match="size mismatch"):
        verify_capture_store(store)
    res1.artifact_path.write_bytes(original_bytes)
    assert verify_capture_store(store).receipt_count == 2

    # 9. Tampering manifest.json causes verify_capture_store to fail closed.
    manifest_file = store / MANIFEST_FILENAME
    original_manifest = manifest_file.read_text(encoding="utf-8")
    drifted = json.loads(original_manifest)
    drifted["versions"].pop()
    manifest_file.write_text(json.dumps(drifted), encoding="utf-8")
    with pytest.raises(CaptureError, match="Manifest version count"):
        verify_capture_store(store)
    manifest_file.write_text(original_manifest, encoding="utf-8")

    # 10. Tampering receipts.jsonl causes verify_capture_store to fail closed.
    receipts_file = store / RECEIPTS_FILENAME
    original_log = receipts_file.read_text(encoding="utf-8")
    receipts_file.write_text(
        original_log.replace("fixture:nse-reissue-002", "fixture:forged-ref"),
        encoding="utf-8",
    )
    with pytest.raises(CaptureError, match="Tampered capture receipt hash"):
        verify_capture_store(store)


def test_capture_opening_evidence_checks_open_at_and_records_late_honestly(tmp_path):
    cal_path, sessions, _ = _make_22_session_calendar(tmp_path)
    target = sessions[0]
    store = tmp_path / "open_store"
    restrictions = tmp_path / "restrictions.csv"
    restrictions.write_text("isin,band\nINE1,20\n", encoding="utf-8")

    # Captured at 09:16 IST (after 09:15 IST open_at) -> honestly logged as late.
    res = capture_evidence_artifact(
        store,
        restrictions,
        kind="opening_restrictions",
        session=target,
        source="fixture:nse-restrictions",
        captured_at=datetime.fromisoformat(f"{target.isoformat()}T09:16:00+05:30"),
        calendar_file=cal_path,
    )
    assert res.timeliness_status == "late"
    assert verify_capture_store(store).receipt_count == 1


def test_prospective_21_session_end_to_end_capture_readiness_and_scan(tmp_path):
    """Verify 21+ sessions can be captured prospectively and scanned without code changes."""
    cal_path, sessions, next_session = _make_22_session_calendar(tmp_path)
    as_of = sessions[-1]
    assert next_session > as_of

    data_dir = tmp_path / "data_raw"
    capture_dir = tmp_path / "prospective_store"
    runner = CliRunner()

    # Create and prospectively capture 21 consecutive daily Bhavcopy partitions.
    for day in sessions:
        partition = _write_partition(data_dir, day, as_of)
        run = runner.invoke(app, [
            "swing", "capture",
            "--capture-dir", str(capture_dir),
            "--input", str(partition),
            "--kind", "bhavcopy",
            "--session", day.isoformat(),
            "--source", "fixture:licensed-cm-eod",
            "--captured-at", f"{day.isoformat()}T19:30:00+05:30",
            "--calendar-file", str(cal_path),
        ])
        assert run.exit_code == 0, run.output
        assert "timeliness=timely_attested" in run.output

    # Supply dated MII status, strict imported instrument_class, and corporate actions for as_of.
    status_path = tmp_path / "mii_status.csv"
    status_path.write_text(
        "observation_date,exchange,segment,symbol,series,isin,exchange_instrument_id,"
        "instrument_name,normal_market_status,normal_market_eligibility,deletion_flag,"
        "source,source_url\n"
        f"{as_of.isoformat()},NSE,CM,ALPHA,EQ,INE000000001,100001,ALPHA,6,1,N,MII,fixture:mii\n"
        f"{as_of.isoformat()},NSE,CM,BETAETF,EQ,INE000000002,100002,BETA,6,1,N,MII,fixture:mii\n"
        f"{as_of.isoformat()},NSE,CM,GAMMA,EQ,INE000000003,100003,GAMMA,6,1,N,MII,fixture:mii\n",
        encoding="utf-8",
    )
    vendor_export = tmp_path / "vendor_classes.csv"
    with vendor_export.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Date", "ISIN", "Series", "InstId", "ClassCode"])
        writer.writerow([as_of.isoformat(), "INE000000001", "EQ", "100001", "ORD"])
        writer.writerow([as_of.isoformat(), "INE000000002", "EQ", "100002", "ETF"])
        writer.writerow([as_of.isoformat(), "INE000000003", "EQ", "100003", "ORD"])
    ic_spec = tmp_path / "ic_spec.json"
    ic_spec.write_text(json.dumps({
        "schema_version": 1,
        "source": "fixture:licensed-class",
        "source_ref": "fixture:class-delivery",
        "date_column": "Date",
        "default_exchange": "NSE",
        "default_segment": "CM",
        "columns": {
            "isin": "ISIN",
            "series": "Series",
            "exchange_instrument_id": "InstId",
            "instrument_class": "ClassCode",
        },
        "class_map": {"ORD": "ordinary_share", "ETF": "etf"},
    }), encoding="utf-8")
    class_csv = tmp_path / "strict_classes.csv"
    import_instrument_class_export(
        vendor_export,
        ic_spec,
        class_csv,
        status_file=status_path,
        require_complete_coverage=True,
    )

    actions_path = tmp_path / "actions.csv"
    actions_path.write_text(
        "symbol,series,isin,action_type,ex_date,source,announcement_date,record_date,"
        "shares_per_old_share,cash_amount,purpose,source_url,retrieved_on\n",
        encoding="utf-8",
    )
    resolutions_path = tmp_path / "resolutions.csv"
    resolutions_path.write_text(
        "event_id,symbol,resolved_symbol,series,isin,action_type,ex_date,"
        "resolution_status,reason,evidence_sources,evidence_source_urls,"
        "exchange_instrument_ids\n",
        encoding="utf-8",
    )

    for kind, src_file in (
        ("mii", status_path),
        ("instrument_class", class_csv),
        ("corporate_actions", actions_path),
    ):
        run = runner.invoke(app, [
            "swing", "capture",
            "--capture-dir", str(capture_dir),
            "--input", str(src_file),
            "--kind", kind,
            "--session", as_of.isoformat(),
            "--source", f"fixture:licensed-{kind}",
            "--captured-at", f"{as_of.isoformat()}T19:45:00+05:30",
        ])
        assert run.exit_code == 0, run.output

    # Verify capture store integrity via CLI.
    verify_run = runner.invoke(app, ["swing", "capture-verify", "--capture-dir", str(capture_dir)])
    assert verify_run.exit_code == 0, verify_run.output
    assert "receipts=24" in verify_run.output

    # Readiness passes ST-02 while keeping ST-04..06 and ST-07 blocked.
    readiness_dir = tmp_path / "readiness"
    ready_run = runner.invoke(app, [
        "swing", "readiness",
        "--as-of", as_of.isoformat(),
        "--prospective",
        "--data-dir", str(data_dir),
        "--calendar-file", str(cal_path),
        "--capture-dir", str(capture_dir),
        "--resolutions-file", str(resolutions_path),
        "--output-dir", str(readiness_dir),
    ])
    assert ready_run.exit_code == 0, ready_run.output
    rep = json.loads((readiness_dir / "readiness_report.json").read_text(encoding="utf-8"))
    assert rep["gates"]["st02_scan"]["ready"] is True
    assert rep["gates"]["st04_06_execution_eval"]["ready"] is False
    assert rep["gates"]["st07_paper_operation"]["ready"] is False

    # Run prospective scan directly from --capture-dir without passing explicit CSV paths.
    scan_dir = tmp_path / "scan_out"
    scan_run = runner.invoke(app, [
        "swing", "scan",
        "--as-of", as_of.isoformat(),
        "--prospective",
        "--data-dir", str(data_dir),
        "--calendar-file", str(cal_path),
        "--capture-dir", str(capture_dir),
        "--resolutions-file", str(resolutions_path),
        "--require-complete-class-coverage",
        "--output-dir", str(scan_dir),
    ])
    assert scan_run.exit_code == 0, scan_run.output
    assert "shortlisted=1" in scan_run.output  # ALPHA qualifies; BETAETF excluded as non-ordinary.
    manifest = json.loads((scan_dir / "manifest.json").read_text(encoding="utf-8"))
    # All 20 prior bhavcopy sessions + 4 as_of essential kinds = 24 pinned evidence hashes.
    assert len(manifest["evidence_version_hashes"]) == 24
    candidates = pl.read_parquet(scan_dir / "candidates.parquet")
    assert candidates["symbol"].to_list() == ["ALPHA"]

    # Fail-closed check: a separate capture store missing 1 prior session bhavcopy blocks scan.
    incomplete_store = tmp_path / "incomplete_store"
    for day in sessions[1:]:  # omit sessions[0]
        part = (
            data_dir / "provider=nse_cm_all_series" / "interval=1d"
            / f"year={day.year}" / f"date={day.isoformat()}.parquet"
        )
        capture_evidence_artifact(
            incomplete_store,
            part,
            kind="bhavcopy",
            session=day,
            source="fixture:licensed-cm-eod",
            captured_at=datetime.fromisoformat(f"{day.isoformat()}T19:30:00+05:30"),
        )
    for kind, src_file in (
        ("mii", status_path),
        ("instrument_class", class_csv),
        ("corporate_actions", actions_path),
    ):
        capture_evidence_artifact(
            incomplete_store,
            src_file,
            kind=kind,  # type: ignore[arg-type]
            session=as_of,
            source=f"fixture:licensed-{kind}",
            captured_at=datetime.fromisoformat(f"{as_of.isoformat()}T19:45:00+05:30"),
        )
    blocked_scan = runner.invoke(app, [
        "swing", "scan",
        "--as-of", as_of.isoformat(),
        "--prospective",
        "--data-dir", str(data_dir),
        "--calendar-file", str(cal_path),
        "--capture-dir", str(incomplete_store),
        "--resolutions-file", str(resolutions_path),
        "--output-dir", str(tmp_path / "blocked_scan"),
    ])
    assert blocked_scan.exit_code == 1
    assert str(sessions[0]) in blocked_scan.output

    # Fail-closed check: a late capture of sessions[0] (captured after as_of cutoff) also blocks.
    late_day = sessions[0]
    late_part = (
        data_dir / "provider=nse_cm_all_series" / "interval=1d"
        / f"year={late_day.year}" / f"date={late_day.isoformat()}.parquet"
    )
    capture_evidence_artifact(
        incomplete_store,
        late_part,
        kind="bhavcopy",
        session=late_day,
        source="fixture:licensed-cm-eod",
        captured_at=datetime.fromisoformat(f"{(as_of + timedelta(days=1)).isoformat()}T09:00:00+05:30"),
    )
    late_scan = runner.invoke(app, [
        "swing", "scan",
        "--as-of", as_of.isoformat(),
        "--prospective",
        "--data-dir", str(data_dir),
        "--calendar-file", str(cal_path),
        "--capture-dir", str(incomplete_store),
        "--resolutions-file", str(resolutions_path),
        "--output-dir", str(tmp_path / "late_scan"),
    ])
    assert late_scan.exit_code == 1
    assert "no_timely_version" in late_scan.output
