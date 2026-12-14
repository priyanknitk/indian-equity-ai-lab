"""Tests for swing evidence-readiness audit and source qualification templates."""

import json
from datetime import date
from pathlib import Path

import polars as pl
from typer.testing import CliRunner

from indian_equity_ai.cli import app
from indian_equity_ai.reference.swing_calendar import CalendarNoticeSpec
from indian_equity_ai.reference.swing_instrument_class import InstrumentClassImportSpec
from indian_equity_ai.reference.swing_versions import EvidenceManifest

AS_OF = date(2025, 12, 22)


def _setup_local_like_fixture(root: Path) -> dict[str, Path]:
    cal = root / "candidate.csv"
    cal.write_text(
        "date,kind,open_at,close_at,cutoff_at,source_ref\n"
        "2025-12-18,regular,2025-12-18T09:15:00+05:30,2025-12-18T15:30:00+05:30,"
        "2025-12-18T20:00:00+05:30,fixture:candidate\n"
        "2025-12-19,regular,2025-12-19T09:15:00+05:30,2025-12-19T15:30:00+05:30,"
        "2025-12-19T20:00:00+05:30,fixture:candidate\n"
        "2025-12-20,closed,,,,fixture:weekend\n"
        "2025-12-21,closed,,,,fixture:weekend\n"
        "2025-12-22,regular,2025-12-22T09:15:00+05:30,2025-12-22T15:30:00+05:30,"
        "2025-12-22T20:00:00+05:30,fixture:candidate\n"
        "2025-12-23,regular,2025-12-23T09:15:00+05:30,2025-12-23T15:30:00+05:30,"
        "2025-12-23T20:00:00+05:30,fixture:candidate\n",
        encoding="utf-8",
    )
    data_dir = root / "data_raw"
    (data_dir / "provider=tejhq").mkdir(parents=True)
    (data_dir / "provider=nse_bhavcopy").mkdir(parents=True)
    for day_str in ("2025-12-18", "2025-12-19", "2025-12-22", "2025-12-23"):
        part = (
            data_dir / "provider=nse_cm_all_series" / "interval=1d"
            / "year=2025" / f"date={day_str}.parquet"
        )
        part.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({
            "date": [date.fromisoformat(day_str)],
            "series": ["EQ"],
            "isin": ["INE1"],
            "symbol": ["ABC"],
            "exchange_instrument_id": ["1001"],
            "open": [100.0],
            "high": [101.0],
            "low": [99.0],
            "close": [100.0],
            "volume": [1000],
            "turnover": [100000.0],
        }).write_parquet(part)
        # Sidecar manifest simulating retrospective bulk retrieval.
        part.with_suffix(".manifest.json").write_text(
            json.dumps({
                "trading_date": day_str,
                "retrieved_at_utc": "2026-12-13T14:20:06+00:00",
            }),
            encoding="utf-8",
        )
    status = root / "status.csv"
    status.write_text(
        "observation_date,exchange,segment,symbol,series,isin,exchange_instrument_id,"
        "instrument_name,normal_market_status,normal_market_eligibility,deletion_flag,"
        "source,source_url,retrieved_at\n"
        "2025-12-22,NSE,CM,ABC,EQ,INE1,1001,ABC,6,1,N,MII,fixture:mii,"
        "2026-12-13T10:42:20+00:00\n",
        encoding="utf-8",
    )
    actions = root / "actions.csv"
    actions.write_text(
        "symbol,series,isin,action_type,ex_date,source,announcement_date,record_date,"
        "shares_per_old_share,cash_amount,purpose,source_url,retrieved_on\n"
        "ABC,EQ,INE1,dividend,2025-12-19,fixture:ca,2025-12-10,, ,1.0,div,fixture,2026-12-13\n",
        encoding="utf-8",
    )
    resolutions = root / "resolutions.csv"
    resolutions.write_text(
        "event_id,symbol,resolved_symbol,series,isin,action_type,ex_date,"
        "resolution_status,reason,evidence_sources,evidence_source_urls,"
        "exchange_instrument_ids\n",
        encoding="utf-8",
    )
    return {
        "data_dir": data_dir,
        "calendar_file": cal,
        "status_file": status,
        "actions_file": actions,
        "resolutions_file": resolutions,
    }


def test_readiness_enumerates_blockers_and_writes_deterministic_package(tmp_path):
    fixture = _setup_local_like_fixture(tmp_path)
    runner = CliRunner()
    out1 = tmp_path / "bundle-1"
    out2 = tmp_path / "bundle-2"
    base_args = [
        "swing", "readiness",
        "--as-of", AS_OF.isoformat(),
        "--data-dir", str(fixture["data_dir"]),
        "--calendar-file", str(fixture["calendar_file"]),
        "--status-observations", str(fixture["status_file"]),
        "--actions-file", str(fixture["actions_file"]),
        "--resolutions-file", str(fixture["resolutions_file"]),
    ]

    for output in (out1, out2):
        run = runner.invoke(app, [*base_args, "--output-dir", str(output)])
        assert run.exit_code == 1, run.output
        assert "BLOCKED_NO_ESTIMATE" in run.output

    # Byte-identical replay across runs.
    m1 = json.loads((out1 / "manifest.json").read_text(encoding="utf-8"))
    m2 = json.loads((out2 / "manifest.json").read_text(encoding="utf-8"))
    assert m1 == m2
    for rel in m1["output_hashes"]:
        assert (out1 / rel).read_bytes() == (out2 / rel).read_bytes()

    # Refuses existing output directory with exit code 2.
    existing = runner.invoke(app, [*base_args, "--output-dir", str(out1)])
    assert existing.exit_code == 2

    report = json.loads((out1 / "readiness_report.json").read_text(encoding="utf-8"))
    assert report["gates"]["st02_scan"]["ready"] is False
    st02_blockers = set(report["gates"]["st02_scan"]["blockers"])
    assert {
        "insufficient_calendar_sessions",
        "missing_evidence_manifest",
        "missing_instrument_class_file",
        "unresolved_corporate_action_in_window",
    }.issubset(st02_blockers)

    usability = report["dataset_usability"]
    assert usability["nse_cm_all_series"]["can_contribute_to_offline_diagnostics"] is True
    assert usability["nse_cm_all_series"]["can_contribute_to_real_scan"] is False
    assert (
        "retrospective_retrieval_without_publication_proof"
        in usability["nse_cm_all_series"]["reasons_cannot_contribute"]
    )
    assert (
        "retrospective_retrieval_without_publication_proof"
        in usability["nse_mii_security_status"]["reasons_cannot_contribute"]
    )
    assert usability["tejhq"]["can_contribute_to_real_scan"] is False
    assert usability["nse_bhavcopy_legacy"]["can_contribute_to_real_scan"] is False

    # Verify generated templates strictly conform to schema field names (no extra keys).
    qual = out1 / "qualification_package"
    ev_tpl = json.loads((qual / "evidence_manifest.template.json").read_text(encoding="utf-8"))
    cal_tpl = json.loads((qual / "calendar_notice_spec.template.json").read_text(encoding="utf-8"))
    ic_tpl = json.loads(
        (qual / "instrument_class_import_spec.template.json").read_text(encoding="utf-8")
    )
    checklist = json.loads(
        (qual / "source_qualification_checklist.json").read_text(encoding="utf-8")
    )

    assert set(ev_tpl) == set(EvidenceManifest.model_fields)
    assert set(cal_tpl) == set(CalendarNoticeSpec.model_fields)
    assert set(ic_tpl) == set(InstrumentClassImportSpec.model_fields)
    assert len(checklist["vendor_qualification_questions"]) == 9
    assert len(checklist["minimum_proof_package"]) == 10
    assert {row["kind"] for row in ev_tpl["versions"]} == {
        "mii",
        "bhavcopy",
        "instrument_class",
        "corporate_actions",
        "opening_restrictions",
        "opening_capacity",
        "costs",
        "benchmark",
    }


def test_readiness_flags_tampered_capture_store(tmp_path):
    fixture = _setup_local_like_fixture(tmp_path)
    bad_store = tmp_path / "tampered_store"
    bad_store.mkdir()
    (bad_store / "receipts.jsonl").write_text('{"corrupt": true}\n', encoding="utf-8")

    runner = CliRunner()
    out = tmp_path / "bad-readiness"
    run = runner.invoke(app, [
        "swing", "readiness",
        "--as-of", AS_OF.isoformat(),
        "--prospective",
        "--data-dir", str(fixture["data_dir"]),
        "--calendar-file", str(fixture["calendar_file"]),
        "--capture-dir", str(bad_store),
        "--resolutions-file", str(fixture["resolutions_file"]),
        "--output-dir", str(out),
    ])
    assert run.exit_code == 1, run.output
    report = json.loads((out / "readiness_report.json").read_text(encoding="utf-8"))
    assert "invalid_capture_store" in report["gates"]["st02_scan"]["blockers"]
    assert report["capture_store"]["status"] == "invalid"
