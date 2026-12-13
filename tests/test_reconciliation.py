from datetime import date

import polars as pl

from indian_equity_ai.data_quality.reconciliation import reconcile_providers


def _bars(rows):
    return pl.DataFrame(
        rows,
        schema={
            "date": pl.Date,
            "symbol": pl.String,
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
        },
        orient="row",
    )


def test_reconciliation_finds_missing_rows_mismatches_and_freshness(tmp_path):
    left_dir = tmp_path / "provider=tejhq" / "interval=1d"
    right_dir = tmp_path / "provider=nse_bhavcopy" / "interval=1d"
    left_dir.mkdir(parents=True)
    right_dir.mkdir(parents=True)

    _bars(
        [
            (date(2026, 12, 9), "AAA", 10, 12, 9, 11, 100),
            (date(2026, 12, 10), "AAA", 10, 12, 9, 11, 100),
            (date(2026, 12, 11), "AAA", 10, 12, 9, 11, 100),
            (date(2026, 12, 12), "BBB", 10, 12, 9, 11, 100),
        ]
    ).write_parquet(left_dir / "symbol=AAA.parquet")
    _bars(
        [
            (date(2026, 12, 9), "AAA", 10, 12, 9, 11.5, 100),
            (date(2026, 12, 10), "AAA", 10, 12, 9, 11, 100),
            (date(2026, 12, 11), "AAA", 10, 12, 9, 11, 100),
            (date(2026, 12, 12), "AAA", 10, 12, 9, 11, 100),
        ]
    ).write_parquet(right_dir / "symbol=AAA.parquet")

    summary, issues = reconcile_providers(
        tmp_path, output_dir=tmp_path / "reports", max_lag_days=10
    )

    assert summary["comparison_window"] == {
        "start": "2026-12-09",
        "end": "2026-12-12",
    }
    assert summary["compared_rows"] == 5
    assert summary["matching_rows"] == 2
    assert summary["issue_counts"] == {
        "missing_left": 1,
        "missing_right": 1,
        "value_mismatch": 1,
    }
    assert summary["freshness"]["tejhq"]["stale"] is False
    assert summary["freshness"]["nse_bhavcopy"]["stale"] is False
    assert issues.height == 3
    assert (tmp_path / "reports" / "summary.json").exists()
    assert (tmp_path / "reports" / "issues.parquet").exists()
