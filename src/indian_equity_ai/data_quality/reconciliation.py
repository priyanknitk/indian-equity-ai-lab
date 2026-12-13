"""Cross-source OHLCV reconciliation and dataset freshness checks."""

import json
from datetime import date
from pathlib import Path

import polars as pl

OHLCV_COLUMNS = ("open", "high", "low", "close", "volume")


def _load_provider(root: Path, provider: str) -> pl.DataFrame:
    pattern = root / f"provider={provider}" / "interval=1d" / "symbol=*.parquet"
    files = sorted(pattern.parent.glob(pattern.name))
    if not files:
        raise FileNotFoundError(f"No Parquet datasets found for provider={provider} under {root}")
    frames = [pl.read_parquet(path) for path in files]
    return pl.concat(frames, how="vertical_relaxed").unique(
        subset=["date", "symbol"], keep="last"
    ).sort(["symbol", "date"])


def reconcile_providers(
    data_dir: Path,
    left_provider: str = "tejhq",
    right_provider: str = "nse_bhavcopy",
    output_dir: Path = Path("data/reconciliation"),
    absolute_tolerance: float = 0.01,
    relative_tolerance: float = 1e-6,
    max_lag_days: int = 4,
    start: date | None = None,
    end: date | None = None,
) -> tuple[dict, pl.DataFrame]:
    """Compare shared-symbol OHLCV and report universe coverage separately."""
    if left_provider == right_provider:
        raise ValueError("Choose two different providers")
    if absolute_tolerance < 0 or relative_tolerance < 0 or max_lag_days < 0:
        raise ValueError("Tolerances and max_lag_days must be non-negative")
    if start and end and start > end:
        raise ValueError("start must be on or before end")

    left_all = _load_provider(data_dir, left_provider)
    right_all = _load_provider(data_dir, right_provider)
    left_latest = left_all["date"].max()
    right_latest = right_all["date"].max()
    reference_latest = max(left_latest, right_latest)

    # The default window is the intersection of available date coverage.
    compare_start = start or max(left_all["date"].min(), right_all["date"].min())
    compare_end = end or min(left_latest, right_latest)
    if compare_start > compare_end:
        raise ValueError("Providers have no overlapping date coverage")

    left_window = left_all.filter(
        (pl.col("date") >= compare_start) & (pl.col("date") <= compare_end)
    )
    right_window = right_all.filter(
        (pl.col("date") >= compare_start) & (pl.col("date") <= compare_end)
    )
    left_symbols = set(left_window["symbol"].unique().to_list())
    right_symbols = set(right_window["symbol"].unique().to_list())
    common_symbols = sorted(left_symbols & right_symbols)
    left_only_symbols = left_symbols - right_symbols
    right_only_symbols = right_symbols - left_symbols
    if not common_symbols:
        raise ValueError(
            "No shared symbols in the comparison window; coverage is available only "
            "when at least one symbol exists in both providers"
        )

    # Coverage differences are summarized separately. Missing bars are meaningful
    # only for symbols represented by both sources in the selected window.
    left = left_window.filter(pl.col("symbol").is_in(common_symbols)).select(
        "date", "symbol", *OHLCV_COLUMNS
    )
    right = right_window.filter(pl.col("symbol").is_in(common_symbols)).select(
        "date", "symbol",
        *[pl.col(column).alias(f"{column}_right") for column in OHLCV_COLUMNS],
    )

    joined = left.join(right, on=["date", "symbol"], how="full", coalesce=True)
    left_present = pl.col("close").is_not_null()
    right_present = pl.col("close_right").is_not_null()
    mismatch_checks = []
    for column in OHLCV_COLUMNS:
        lhs, rhs = pl.col(column), pl.col(f"{column}_right")
        if column == "volume":
            mismatch_checks.append(lhs != rhs)
        else:
            allowed = absolute_tolerance + relative_tolerance * pl.max_horizontal(
                lhs.abs(), rhs.abs()
            )
            mismatch_checks.append((lhs - rhs).abs() > allowed)

    joined = joined.with_columns(
        pl.when(~left_present & right_present).then(pl.lit("missing_left"))
        .when(left_present & ~right_present).then(pl.lit("missing_right"))
        .when(pl.any_horizontal(*mismatch_checks)).then(pl.lit("value_mismatch"))
        .otherwise(pl.lit("match")).alias("status")
    ).sort(["date", "symbol"])
    issues = joined.filter(pl.col("status") != "match")

    today = date.today()

    def provider_stats(frame: pl.DataFrame, latest: date) -> dict:
        lag_vs_peer = (reference_latest - latest).days
        age_days = (today - latest).days
        return {
            "rows": frame.height,
            "symbols": frame["symbol"].n_unique(),
            "first_date": str(frame["date"].min()),
            "latest_date": str(latest),
            "lag_calendar_days_vs_latest_source": lag_vs_peer,
            "age_calendar_days": age_days,
            "stale": age_days > max_lag_days,
        }

    counts = {
        status: issues.filter(pl.col("status") == status).height
        for status in ("missing_left", "missing_right", "value_mismatch")
    }
    summary = {
        "schema_version": 2,
        "left_provider": left_provider,
        "right_provider": right_provider,
        "comparison_window": {"start": str(compare_start), "end": str(compare_end)},
        "comparison_scope": "shared_symbols_only",
        "compared_symbols": len(common_symbols),
        "compared_rows": joined.height,
        "matching_rows": joined.filter(pl.col("status") == "match").height,
        "issue_rows": issues.height,
        "issue_counts": counts,
        "coverage": {
            "left_symbols": len(left_symbols),
            "right_symbols": len(right_symbols),
            "common_symbols": len(common_symbols),
            "left_only_symbols": len(left_only_symbols),
            "right_only_symbols": len(right_only_symbols),
            "left_rows_in_window": left_window.height,
            "right_rows_in_window": right_window.height,
            "left_only_symbol_rows": left_window.filter(
                pl.col("symbol").is_in(sorted(left_only_symbols))
            ).height,
            "right_only_symbol_rows": right_window.filter(
                pl.col("symbol").is_in(sorted(right_only_symbols))
            ).height,
        },
        "reference_latest_date": str(reference_latest),
        "max_lag_days": max_lag_days,
        "freshness": {
            left_provider: provider_stats(left_all, left_latest),
            right_provider: provider_stats(right_all, right_latest),
        },
        "generated_for_date": today.isoformat(),
        "interpretation": (
            "OHLCV issues are evaluated only for symbols represented by both providers "
            "within the comparison window. Symbols and rows exclusive to one provider "
            "are reported separately as universe coverage differences. Missing bars "
            "within shared symbols may still indicate a source gap, suspension, or "
            "series change. TejHQ and NSE Bhavcopy share the same underlying exchange "
            "publication."
        ),
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    issues.write_parquet(output_dir / "issues.parquet", compression="zstd")
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary, issues
