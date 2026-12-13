"""Empirical diagnostics for split and bonus events against immutable raw OHLCV."""

import csv
import json
import math
from pathlib import Path

import polars as pl

from indian_equity_ai.reference.corporate_action_gap_audit import (
    read_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    CorporateActionIdentityResolution,
)
from indian_equity_ai.reference.corporate_actions import (
    CorporateAction,
    read_corporate_actions_csv,
)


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


def _load_symbol_bars(data_dir: Path, provider: str, symbol: str) -> pl.DataFrame | None:
    path = (
        data_dir / f"provider={provider}" / "interval=1d"
        / f"symbol={_safe_symbol(symbol)}.parquet"
    )
    if not path.exists():
        return None
    frame = pl.read_parquet(path)
    required = {"date", "open", "high", "low", "close", "volume"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{path} is missing OHLCV columns: {sorted(missing)}")
    return frame.with_columns(pl.col("date").cast(pl.Date, strict=False)).filter(
        pl.col("date").is_not_null()
    ).sort("date").unique(subset=["date"], keep="last")


def build_corporate_action_adjustment_audit(
    actions: list[CorporateAction],
    resolutions: list[CorporateActionIdentityResolution],
    data_dir: Path,
    provider: str = "tejhq",
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Compare raw pre-ex-date and ex-date bars; never modify bars or action records.

    The expected post/pre price scale is 1 / shares_per_old_share. Observed
    open/close ratios are diagnostic only and are not treated as validation
    assertions because market movement and trading conditions affect prices.
    """
    resolution_by_id = {item.event_id: item for item in resolutions}
    bars_cache: dict[str, pl.DataFrame | None] = {}
    rows: list[dict[str, object]] = []

    for action in actions:
        if action.action_type not in {"split", "bonus"}:
            continue
        resolution = resolution_by_id.get(action.event_id)
        resolved_symbol = (
            resolution.resolved_symbol
            if resolution and resolution.resolution_status.startswith("resolved_")
            else ""
        )
        row: dict[str, object] = {
            "event_id": action.event_id,
            "symbol": action.symbol,
            "resolved_symbol": resolved_symbol,
            "series": action.series or "",
            "isin": (resolution.isin if resolution else "") or action.isin or "",
            "action_type": action.action_type,
            "ex_date": action.ex_date.isoformat(),
            "shares_per_old_share": str(action.shares_per_old_share),
            "expected_post_pre_price_ratio": (
                float(1 / action.shares_per_old_share)
                if action.shares_per_old_share else None
            ),
            "resolution_status": resolution.resolution_status if resolution else "missing_resolution",
            "previous_bar_date": "",
            "previous_close": None,
            "ex_date_open": None,
            "ex_date_high": None,
            "ex_date_low": None,
            "ex_date_close": None,
            "ex_date_volume": None,
            "calendar_days_from_previous_bar": None,
            "observed_open_previous_close_ratio": None,
            "observed_close_previous_close_ratio": None,
            "open_ratio_deviation_pct": None,
            "close_ratio_deviation_pct": None,
            "audit_status": "",
            "interpretation": (
                "Diagnostic only; price movement, suspensions, liquidity and "
                "other simultaneous events can explain deviations."
            ),
            "action_source": action.source,
            "action_source_url": action.source_url,
        }
        if not resolved_symbol:
            row["audit_status"] = "unresolved_identity"
            rows.append(row)
            continue

        if resolved_symbol not in bars_cache:
            bars_cache[resolved_symbol] = _load_symbol_bars(
                data_dir, provider, resolved_symbol
            )
        bars = bars_cache[resolved_symbol]
        if bars is None:
            row["audit_status"] = "missing_symbol_dataset"
            rows.append(row)
            continue

        previous = bars.filter(pl.col("date") < action.ex_date).tail(1)
        ex_day = bars.filter(pl.col("date") == action.ex_date).head(1)
        if previous.is_empty():
            row["audit_status"] = (
                "missing_ex_date_bar" if ex_day.is_empty() else "missing_previous_bar"
            )
            rows.append(row)
            continue

        previous_record = previous.row(0, named=True)
        previous_close = _number(previous_record.get("close"))
        row["previous_bar_date"] = previous_record["date"].isoformat()
        row["previous_close"] = previous_close
        row["calendar_days_from_previous_bar"] = (
            action.ex_date - previous_record["date"]
        ).days
        if ex_day.is_empty():
            row["audit_status"] = "missing_ex_date_bar"
            rows.append(row)
            continue

        ex_record = ex_day.row(0, named=True)
        for field in ("open", "high", "low", "close", "volume"):
            row[f"ex_date_{field}"] = _number(ex_record.get(field))
        ex_open = _number(ex_record.get("open"))
        ex_close = _number(ex_record.get("close"))
        expected = row["expected_post_pre_price_ratio"]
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
    summary: dict[str, object] = {
        "provider": provider,
        "total_split_bonus_actions": len(rows),
        "audit_status_counts": dict(sorted(status_counts.items())),
        "rows_with_raw_pre_and_ex_date_bars": status_counts.get("ready_for_review", 0),
        "policy": {
            "raw_ohlcv_modified": False,
            "corporate_action_records_modified": False,
            "automatic_ratio_correction": False,
            "price_continuity_is_proof_of_correctness": False,
            "previous_bar_selection": "latest available bar strictly before ex-date",
            "expected_price_scale": "1 / shares_per_old_share",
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
        "resolution_status", "previous_bar_date", "previous_close", "ex_date_open",
        "ex_date_high", "ex_date_low", "ex_date_close", "ex_date_volume",
        "calendar_days_from_previous_bar", "observed_open_previous_close_ratio",
        "observed_close_previous_close_ratio", "open_ratio_deviation_pct",
        "close_ratio_deviation_pct", "audit_status", "interpretation",
        "action_source", "action_source_url",
    ]
    with (output_dir / "corporate_action_adjustment_audit.csv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def run_corporate_action_adjustment_audit(
    actions_path: Path,
    resolutions_path: Path,
    data_dir: Path,
    output_dir: Path,
    provider: str = "tejhq",
) -> dict[str, object]:
    """Read project inputs, build the audit and persist outputs."""
    actions = read_corporate_actions_csv(actions_path)
    resolutions = read_corporate_action_resolution_csv(resolutions_path)
    rows, summary = build_corporate_action_adjustment_audit(
        actions, resolutions, data_dir, provider
    )
    write_corporate_action_adjustment_audit(rows, summary, output_dir)
    return summary
