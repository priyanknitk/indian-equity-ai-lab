import hashlib
import json
from pathlib import Path

import polars as pl

from indian_equity_ai.data_quality.nse_cm_audit import run_nse_cm_quality_audit


def _write_day(root: Path, day: str, rows: list[dict[str, object]]) -> None:
    provider_dir = root / "provider=nse_cm_all_series" / "interval=1d" / "year=2026"
    provider_dir.mkdir(parents=True, exist_ok=True)
    parquet = provider_dir / f"date={day}.parquet"
    pl.DataFrame(rows).write_parquet(parquet)
    manifest = {
        "trading_date": day,
        "rows": len(rows),
        "source_generation": "udiff_v1",
        "source_file": "",
        "warning_rows": sum(bool(row["validation_warnings"]) for row in rows),
        "conflict_rows": 0,
        "target_sha256": hashlib.sha256(parquet.read_bytes()).hexdigest(),
    }
    parquet.with_suffix(".manifest.json").write_text(json.dumps(manifest))


def _row(day: str, symbol: str, series: str, isin: str | None, warning: str = ""):
    return {
        "date": day,
        "symbol": symbol,
        "series": series,
        "isin": isin,
        "open": 10.0,
        "high": 11.0,
        "low": 9.0,
        "close": 10.5,
        "volume": 100,
        "source_generation": "udiff_v1",
        "source_archive_sha256": "archive-hash",
        "source_file": "source.zip",
        "source_row_number": 2,
        "validation_status": "warning" if warning else "ok",
        "validation_warnings": warning,
    }


def test_quality_audit_reports_series_warnings_and_identity_conflicts(tmp_path):
    data_dir = tmp_path / "raw"
    archive_dir = tmp_path / "archives"
    output_dir = tmp_path / "audit"
    _write_day(data_dir, "2026-01-02", [
        _row("2026-01-02", "ABC", "EQ", "INE000A01001", "invalid volume"),
        _row("2026-01-02", "ABC", "EQ", "INE000A01002"),
        _row("2026-01-02", "XYZ", "SM", "INE000B01001"),
    ])
    _write_day(data_dir, "2026-01-05", [
        _row("2026-01-05", "ABC", "EQ", "INE000A01002"),
    ])

    summary = run_nse_cm_quality_audit(data_dir, archive_dir, output_dir)

    assert summary["rows"] == 4
    assert summary["distinct_symbols"] == 2
    assert summary["distinct_isins"] == 3
    assert summary["distinct_series"] == 2
    assert summary["rows_with_warnings"] == 1
    assert summary["exact_date_symbol_series_isin_conflicts"] == 1
    assert summary["symbol_series_with_multiple_isins_over_period"] == 1
    assert summary["policy"]["validity_intervals_inferred"] is False

    warning_types = pl.read_csv(output_dir / "warning_types.csv")
    assert warning_types.to_dicts() == [{"warning": "invalid volume", "occurrences": 1}]
    conflicts = pl.read_csv(output_dir / "exact_date_identity_conflicts.csv")
    assert conflicts.height == 1
    assert conflicts["symbol"][0] == "ABC"
    assert (output_dir / "series_coverage.csv").is_file()
    assert (output_dir / "integrity_issues.csv").is_file()


def test_quality_audit_flags_missing_manifest(tmp_path):
    data_dir = tmp_path / "raw"
    provider_dir = data_dir / "provider=nse_cm_all_series" / "interval=1d" / "year=2026"
    provider_dir.mkdir(parents=True)
    pl.DataFrame([_row("2026-01-02", "ABC", "EQ", "INE000A01001")]).write_parquet(
        provider_dir / "date=2026-01-02.parquet"
    )

    summary = run_nse_cm_quality_audit(data_dir, tmp_path / "archives", tmp_path / "audit")

    assert summary["integrity_issue_count"] == 1
    issues = pl.read_csv(tmp_path / "audit" / "integrity_issues.csv")
    assert issues["issue"][0] == "missing_manifest"
