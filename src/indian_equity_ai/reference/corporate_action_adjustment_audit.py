"""Series-aware empirical diagnostics for corporate-action price adjustments."""

import csv
import json
import math
from pathlib import Path

import polars as pl

from indian_equity_ai.reference.corporate_action_gap_audit import read_corporate_action_resolution_csv
from indian_equity_ai.reference.corporate_action_resolution import CorporateActionIdentityResolution
from indian_equity_ai.reference.corporate_actions import CorporateAction, read_corporate_actions_csv

ALL_SERIES_PROVIDER = "nse_cm_all_series"
BAR_COLUMNS = ["date", "symbol", "series", "isin", "open", "high", "low", "close", "volume"]


def _safe_symbol(symbol: str) -> str:
    return "".join(char for char in symbol.upper() if char.isalnum() or char in "-_")


def _number(value: object) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _empty_market() -> pl.DataFrame:
    return pl.DataFrame(schema={
        "date": pl.Date, "symbol": pl.String, "series": pl.String, "isin": pl.String,
        "open": pl.Float64, "high": pl.Float64, "low": pl.Float64,
        "close": pl.Float64, "volume": pl.Int64,
    })


def _load_symbol_bars(data_dir: Path, provider: str, symbol: str) -> pl.DataFrame | None:
    path = data_dir / f"provider={provider}" / "interval=1d" / f"symbol={_safe_symbol(symbol)}.parquet"
    if not path.exists():
        return None
    frame = pl.read_parquet(path)
    required = {"date", "open", "high", "low", "close", "volume"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{path} is missing OHLCV columns: {sorted(missing)}")
    additions = []
    if "symbol" not in frame.columns:
        additions.append(pl.lit(symbol).alias("symbol"))
    if "series" not in frame.columns:
        additions.append(pl.lit(None, dtype=pl.String).alias("series"))
    if "isin" not in frame.columns:
        additions.append(pl.lit(None, dtype=pl.String).alias("isin"))
    if additions:
        frame = frame.with_columns(additions)
    return (
        frame.with_columns(pl.col("date").cast(pl.Date, strict=False))
        .filter(pl.col("date").is_not_null())
        .sort("date")
        .unique(subset=["date"], keep="last")
    )


def _load_all_series_candidate_bars(
    data_dir: Path,
    actions: list[CorporateAction],
    resolutions: list[CorporateActionIdentityResolution],
) -> pl.DataFrame:
    provider_dir = data_dir / f"provider={ALL_SERIES_PROVIDER}" / "interval=1d"
    if not list(provider_dir.glob("year=*/date=*.parquet")):
        return _empty_market()
    resolution_by_id = {item.event_id: item for item in resolutions}
    predicates: list[pl.Expr] = []
    for action in actions:
        resolution = resolution_by_id.get(action.event_id)
        if not resolution or not resolution.resolution_status.startswith("resolved_"):
            continue
        symbol = resolution.resolved_symbol
        series = (action.series or resolution.series or "").upper()
        isin = (resolution.isin or action.isin or "").upper()
        if not symbol or not series:
            continue
        symbol_series = (pl.col("symbol") == symbol) & (pl.col("series") == series)
        if isin:
            predicates.append(
                ((pl.col("isin") == isin) & (pl.col("series") == series))
                | (pl.col("isin").is_null() & symbol_series)
            )
        else:
            predicates.append(symbol_series)
    if not predicates:
        return _empty_market()
    predicate = predicates[0]
    for item in predicates[1:]:
        predicate = predicate | item
    return (
        pl.scan_parquet(str(provider_dir / "year=*" / "date=*.parquet"))
        .select(BAR_COLUMNS)
        .filter(predicate)
        .with_columns(pl.col("date").cast(pl.Date, strict=False))
        .filter(pl.col("date").is_not_null())
        .collect()
    )


def _select_identity_bars(
    market: pl.DataFrame, symbol: str, series: str, isin: str
) -> tuple[pl.DataFrame, str, str | None]:
    by_symbol_series = market.filter(
        (pl.col("symbol") == symbol) & (pl.col("series") == series)
    )
    if isin:
        exact = market.filter((pl.col("isin") == isin) & (pl.col("series") == series))
        legacy = by_symbol_series.filter(pl.col("isin").is_null())
        conflicting = by_symbol_series.filter(
            pl.col("isin").is_not_null() & (pl.col("isin") != isin)
        )
        if not exact.is_empty():
            if not conflicting.is_empty():
                legacy = legacy.head(0)
            selected = pl.concat([exact, legacy], how="vertical_relaxed")
            method = "isin_plus_legacy_symbol_series" if not legacy.is_empty() else "isin_and_series"
            return selected.sort("date"), method, None
        if not legacy.is_empty():
            if not conflicting.is_empty():
                return legacy.head(0), "", "Legacy rows overlap a different observed ISIN for this symbol/series"
            return legacy.sort("date"), "legacy_symbol_series", None
        return exact, "isin_and_series", None
    if by_symbol_series.is_empty():
        return by_symbol_series, "", None
    observed_isins = by_symbol_series["isin"].drop_nulls().unique().to_list()
    if len(observed_isins) > 1:
        return by_symbol_series.head(0), "", "No action ISIN; market symbol/series maps to multiple ISINs"
    method = "symbol_series_only" if observed_isins else "legacy_symbol_series_only"
    return by_symbol_series.sort("date"), method, None


def build_corporate_action_adjustment_audit(
    actions: list[CorporateAction],
    resolutions: list[CorporateActionIdentityResolution],
    data_dir: Path,
    provider: str = "tejhq",
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Compare identity-matched pre-event and ex-date bars without mutating inputs."""
    selected_actions = [a for a in actions if a.action_type in {"split", "bonus"}]
    resolution_by_id = {item.event_id: item for item in resolutions}
    all_series = (
        _load_all_series_candidate_bars(data_dir, selected_actions, resolutions)
        if provider == ALL_SERIES_PROVIDER else None
    )
    symbol_cache: dict[str, pl.DataFrame | None] = {}
    rows: list[dict[str, object]] = []
    identity_methods: dict[str, int] = {}

    for action in selected_actions:
        resolution = resolution_by_id.get(action.event_id)
        resolved = bool(resolution and resolution.resolution_status.startswith("resolved_"))
        symbol = resolution.resolved_symbol if resolved else ""
        series = (action.series or (resolution.series if resolution else "") or "").upper()
        isin = ((resolution.isin if resolution else "") or action.isin or "").upper()
        row: dict[str, object] = {
            "event_id": action.event_id, "symbol": action.symbol,
            "resolved_symbol": symbol, "series": series, "isin": isin,
            "action_type": action.action_type, "ex_date": action.ex_date.isoformat(),
            "shares_per_old_share": str(action.shares_per_old_share),
            "expected_post_pre_price_ratio": float(1 / action.shares_per_old_share) if action.shares_per_old_share else None,
            "resolution_status": resolution.resolution_status if resolution else "missing_resolution",
            "market_identity_match": "", "previous_bar_date": "",
            "previous_bar_symbol": "", "previous_bar_series": "", "previous_bar_isin": "",
            "previous_close": None, "ex_date_symbol": "", "ex_date_series": "",
            "ex_date_isin": "", "ex_date_open": None, "ex_date_high": None,
            "ex_date_low": None, "ex_date_close": None, "ex_date_volume": None,
            "calendar_days_from_previous_bar": None,
            "observed_open_previous_close_ratio": None,
            "observed_close_previous_close_ratio": None,
            "open_ratio_deviation_pct": None, "close_ratio_deviation_pct": None,
            "audit_status": "",
            "interpretation": "Diagnostic only; market movement, suspensions and liquidity can explain deviations.",
            "action_source": action.source, "action_source_url": action.source_url,
        }
        if not symbol or not series:
            row["audit_status"] = "unresolved_identity"
            rows.append(row)
            continue

        if provider == ALL_SERIES_PROVIDER:
            assert all_series is not None
            bars, method, error = _select_identity_bars(all_series, symbol, series, isin)
            if error:
                row["audit_status"] = "ambiguous_market_identity"
                row["interpretation"] = error
                rows.append(row)
                continue
            if bars.is_empty():
                row["audit_status"] = "missing_series_dataset"
                rows.append(row)
                continue
            row["market_identity_match"] = method
            identity_methods[method] = identity_methods.get(method, 0) + 1
        else:
            if symbol not in symbol_cache:
                symbol_cache[symbol] = _load_symbol_bars(data_dir, provider, symbol)
            bars = symbol_cache[symbol]
            if bars is None:
                row["audit_status"] = "missing_symbol_dataset"
                rows.append(row)
                continue
            if bars["series"].null_count() == 0:
                bars = bars.filter(pl.col("series") == series)
                if bars.is_empty():
                    row["audit_status"] = "missing_series_dataset"
                    rows.append(row)
                    continue
            row["market_identity_match"] = "provider_symbol_dataset"
            identity_methods["provider_symbol_dataset"] = identity_methods.get("provider_symbol_dataset", 0) + 1

        if not bars.group_by("date").len().filter(pl.col("len") > 1).is_empty():
            row["audit_status"] = "ambiguous_market_rows"
            row["interpretation"] = "Multiple candidate rows exist on a date; no arbitrary row was selected."
            rows.append(row)
            continue
        previous = bars.filter(pl.col("date") < action.ex_date).sort("date").tail(1)
        ex_day = bars.filter(pl.col("date") == action.ex_date)
        if previous.is_empty():
            row["audit_status"] = "missing_ex_date_bar" if ex_day.is_empty() else "missing_previous_bar"
            rows.append(row)
            continue
        previous_record = previous.row(0, named=True)
        previous_close = _number(previous_record.get("close"))
        row["previous_bar_date"] = previous_record["date"].isoformat()
        row["previous_bar_symbol"] = previous_record.get("symbol") or ""
        row["previous_bar_series"] = previous_record.get("series") or ""
        row["previous_bar_isin"] = previous_record.get("isin") or ""
        row["previous_close"] = previous_close
        row["calendar_days_from_previous_bar"] = (action.ex_date - previous_record["date"]).days
        if ex_day.is_empty():
            row["audit_status"] = "missing_ex_date_bar"
            rows.append(row)
            continue
        ex_record = ex_day.row(0, named=True)
        row["ex_date_symbol"] = ex_record.get("symbol") or ""
        row["ex_date_series"] = ex_record.get("series") or ""
        row["ex_date_isin"] = ex_record.get("isin") or ""
        for field in ("open", "high", "low", "close", "volume"):
            row[f"ex_date_{field}"] = _number(ex_record.get(field))
        expected = row["expected_post_pre_price_ratio"]
        ex_open = _number(ex_record.get("open"))
        ex_close = _number(ex_record.get("close"))
        if previous_close is not None and previous_close > 0 and expected is not None:
            open_ratio = ex_open / previous_close if ex_open is not None else None
            close_ratio = ex_close / previous_close if ex_close is not None else None
            row["observed_open_previous_close_ratio"] = open_ratio
            row["observed_close_previous_close_ratio"] = close_ratio
            if open_ratio is not None:
                row["open_ratio_deviation_pct"] = (open_ratio / expected - 1) * 100
            if close_ratio is not None:
                row["close_ratio_deviation_pct"] = (close_ratio / expected - 1) * 100
        row["audit_status"] = "ready_for_review"
        rows.append(row)

    status_counts: dict[str, int] = {}
    for row in rows:
        status = str(row["audit_status"])
        status_counts[status] = status_counts.get(status, 0) + 1
    summary = {
        "provider": provider, "total_split_bonus_actions": len(rows),
        "audit_status_counts": dict(sorted(status_counts.items())),
        "rows_with_raw_pre_and_ex_date_bars": status_counts.get("ready_for_review", 0),
        "identity_match_method_counts": dict(sorted(identity_methods.items())),
        "policy": {
            "raw_ohlcv_modified": False, "corporate_action_records_modified": False,
            "automatic_ratio_correction": False, "price_continuity_is_proof_of_correctness": False,
            "previous_bar_selection": "latest identity-matched bar strictly before ex-date",
            "expected_price_scale": "1 / shares_per_old_share",
            "all_series_primary_identity": "ISIN + series",
            "legacy_fallback": "null-ISIN rows matched by exact symbol + series only; blocked by conflicting observed ISIN",
            "cross_series_fallback": False, "symbol_only_fallback": False,
            "interpretation": "diagnostic only; no pass/fail threshold is applied",
        },
    }
    return rows, summary


def write_corporate_action_adjustment_audit(
    rows: list[dict[str, object]], summary: dict[str, object], output_dir: Path
) -> None:
    """Write event-level CSV and JSON summary."""
    output_dir.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0]) if rows else [
        "event_id", "symbol", "resolved_symbol", "series", "isin", "action_type",
        "ex_date", "shares_per_old_share", "expected_post_pre_price_ratio",
        "resolution_status", "market_identity_match", "previous_bar_date",
        "previous_bar_symbol", "previous_bar_series", "previous_bar_isin", "previous_close",
        "ex_date_symbol", "ex_date_series", "ex_date_isin", "ex_date_open",
        "ex_date_high", "ex_date_low", "ex_date_close", "ex_date_volume",
        "calendar_days_from_previous_bar", "observed_open_previous_close_ratio",
        "observed_close_previous_close_ratio", "open_ratio_deviation_pct",
        "close_ratio_deviation_pct", "audit_status", "interpretation",
        "action_source", "action_source_url",
    ]
    with (output_dir / "corporate_action_adjustment_audit.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def run_corporate_action_adjustment_audit(
    actions_path: Path, resolutions_path: Path, data_dir: Path,
    output_dir: Path, provider: str = "tejhq",
) -> dict[str, object]:
    """Read project inputs, build the audit and persist outputs."""
    actions = read_corporate_actions_csv(actions_path)
    resolutions = read_corporate_action_resolution_csv(resolutions_path)
    rows, summary = build_corporate_action_adjustment_audit(actions, resolutions, data_dir, provider)
    write_corporate_action_adjustment_audit(rows, summary, output_dir)
    return summary
