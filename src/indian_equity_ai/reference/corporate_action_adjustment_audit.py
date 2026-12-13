"""Series-aware empirical diagnostics for corporate-action price adjustments."""

import csv
import json
import math
from bisect import bisect_right
from datetime import date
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

ALL_SERIES_PROVIDER = "nse_cm_all_series"
MAX_PREVIOUS_SESSION_GAP = 1
BAR_COLUMNS = [
    "date", "symbol", "series", "isin", "exchange_instrument_id",
    "open", "high", "low", "close", "volume",
]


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
        "exchange_instrument_id": pl.String,
        "open": pl.Float64, "high": pl.Float64, "low": pl.Float64,
        "close": pl.Float64, "volume": pl.Int64,
    })


def _load_nse_session_dates(data_dir: Path) -> list[date]:
    """Read published NSE session dates from the all-series date partitions.

    Each partition represents a date for which the exchange published a CM
    Bhavcopy. This naturally accounts for weekends, holidays and exceptional
    weekend sessions without treating every weekday as a trading session.
    """
    provider_dir = data_dir / f"provider={ALL_SERIES_PROVIDER}" / "interval=1d"
    sessions: set[date] = set()
    for path in provider_dir.glob("year=*/date=*.parquet"):
        date_text = path.stem.removeprefix("date=")
        try:
            sessions.add(date.fromisoformat(date_text))
        except ValueError:
            continue
    return sorted(sessions)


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
            identity_predicate = (pl.col("isin") == isin) & (pl.col("series") == series)
            identity_predicate = identity_predicate | symbol_series
            if len(resolution.exchange_instrument_ids) == 1:
                instrument_id = resolution.exchange_instrument_ids[0]
                identity_predicate = identity_predicate | (
                    (pl.col("exchange_instrument_id") == instrument_id)
                    & (pl.col("series") == series)
                )
            predicates.append(identity_predicate)
        else:
            predicates.append(symbol_series)
    if not predicates:
        return _empty_market()
    predicate = predicates[0]
    for item in predicates[1:]:
        predicate = predicate | item
    scan_schema = {
        "date": pl.Date,
        "symbol": pl.String,
        "series": pl.String,
        "isin": pl.String,
        "exchange_instrument_id": pl.String,
        "open": pl.Float64,
        "high": pl.Float64,
        "low": pl.Float64,
        "close": pl.Float64,
        "volume": pl.Int64,
    }
    return (
        pl.scan_parquet(
            str(provider_dir / "year=*" / "date=*.parquet"),
            hive_partitioning=False,
            schema=scan_schema,
            extra_columns="ignore",
        )
        .select(BAR_COLUMNS)
        .filter(predicate)
        .with_columns(pl.col("date").cast(pl.Date, strict=False))
        .filter(pl.col("date").is_not_null())
        .collect()
    )


def _select_identity_bars(
    market: pl.DataFrame,
    symbol: str,
    series: str,
    isin: str,
    ex_date: date,
    event_instrument_ids: tuple[str, ...] = (),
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

        # Permit a different predecessor ISIN only when the exact ex-date
        # Bhavcopy row confirms the single instrument ID on this event's
        # exact-date identity resolution.
        confirmed_instrument_id = ""
        if len(event_instrument_ids) == 1:
            proposed_id = event_instrument_ids[0]
            ex_date_identity = exact.filter(
                (pl.col("date") == ex_date) & (pl.col("symbol") == symbol)
            )
            if not ex_date_identity.filter(
                pl.col("exchange_instrument_id") == proposed_id
            ).is_empty():
                confirmed_instrument_id = proposed_id

        instrument_predecessors = market.head(0)
        if confirmed_instrument_id:
            instrument_predecessors = market.filter(
                (pl.col("exchange_instrument_id") == confirmed_instrument_id)
                & (pl.col("series") == series)
                & (pl.col("isin").is_null() | (pl.col("isin") != isin))
            )
        if not exact.is_empty():
            if not conflicting.is_empty():
                legacy = legacy.head(0)
            selected = (
                pl.concat(
                    [exact, instrument_predecessors, legacy], how="vertical_relaxed"
                )
                .unique(subset=BAR_COLUMNS, keep="first", maintain_order=True)
            )
            method = (
                "isin_and_event_instrument_id_series"
                if not instrument_predecessors.is_empty()
                else "isin_plus_legacy_symbol_series"
                if not legacy.is_empty()
                else "isin_and_series"
            )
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
    nse_session_dates = (
        _load_nse_session_dates(data_dir) if provider == ALL_SERIES_PROVIDER else []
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
            "previous_bar_identity_match": "",
            "previous_close": None, "ex_date_symbol": "", "ex_date_series": "",
            "ex_date_isin": "", "ex_date_open": None, "ex_date_high": None,
            "ex_date_low": None, "ex_date_close": None, "ex_date_volume": None,
            "calendar_days_from_previous_bar": None,
            "observed_nse_sessions_since_previous_bar": None,
            "previous_bar_freshness_status": "unavailable",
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

        ex_record = None
        if provider == ALL_SERIES_PROVIDER:
            assert all_series is not None
            ex_day = all_series.filter(
                (pl.col("date") == action.ex_date)
                & (pl.col("symbol") == symbol)
                & (pl.col("series") == series)
            )
            if isin:
                exact_ex_day = ex_day.filter(pl.col("isin") == isin)
                if exact_ex_day.is_empty():
                    # Preserve the existing null-ISIN fallback for exact
                    # symbol+series rows; the selector separately blocks it
                    # when conflicting non-null ISINs exist.
                    ex_day = ex_day.filter(pl.col("isin").is_null())
                else:
                    ex_day = exact_ex_day
            if ex_day.height > 1:
                row["audit_status"] = "ambiguous_market_rows"
                row["interpretation"] = "Multiple exact ex-date identity rows exist; no arbitrary row was selected."
                rows.append(row)
                continue
            if not ex_day.is_empty():
                ex_record = ex_day.row(0, named=True)
                row["ex_date_symbol"] = ex_record.get("symbol") or ""
                row["ex_date_series"] = ex_record.get("series") or ""
                row["ex_date_isin"] = ex_record.get("isin") or ""
                for field in ("open", "high", "low", "close", "volume"):
                    row[f"ex_date_{field}"] = _number(ex_record.get(field))

        if provider == ALL_SERIES_PROVIDER:
            assert all_series is not None
            bars, method, error = _select_identity_bars(
                all_series, symbol, series, isin, action.ex_date,
                resolution.exchange_instrument_ids if resolution else (),
            )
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

        if provider != ALL_SERIES_PROVIDER:
            ex_day = bars.filter(pl.col("date") == action.ex_date)
            if ex_day.height > 1:
                row["audit_status"] = "ambiguous_market_rows"
                row["interpretation"] = "Multiple candidate ex-date rows exist; no arbitrary row was selected."
                rows.append(row)
                continue
            ex_record = ex_day.row(0, named=True) if not ex_day.is_empty() else None
            if ex_record is not None:
                row["ex_date_symbol"] = ex_record.get("symbol") or ""
                row["ex_date_series"] = ex_record.get("series") or ""
                row["ex_date_isin"] = ex_record.get("isin") or ""
                for field in ("open", "high", "low", "close", "volume"):
                    row[f"ex_date_{field}"] = _number(ex_record.get(field))

        previous = bars.filter(pl.col("date") < action.ex_date).sort("date").tail(1)
        if previous.is_empty():
            row["audit_status"] = "missing_ex_date_bar" if ex_record is None else "missing_previous_bar"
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
        if nse_session_dates:
            session_gap = (
                bisect_right(nse_session_dates, action.ex_date)
                - bisect_right(nse_session_dates, previous_record["date"])
            )
            row["observed_nse_sessions_since_previous_bar"] = session_gap
            row["previous_bar_freshness_status"] = (
                "stale" if session_gap > MAX_PREVIOUS_SESSION_GAP else "within_observed_limit"
            )
        if ex_record is None:
            row["audit_status"] = "missing_ex_date_bar"
            rows.append(row)
            continue
        if not bars.group_by("date").len().filter(pl.col("len") > 1).is_empty():
            row["audit_status"] = "ambiguous_market_rows"
            row["interpretation"] = "Multiple candidate rows exist on a date; no arbitrary row was selected."
            rows.append(row)
            continue
        previous_isin = previous_record.get("isin") or ""
        previous_instrument_id = previous_record.get("exchange_instrument_id") or ""
        ex_instrument_id = ex_record.get("exchange_instrument_id") or ""
        event_instrument_ids = resolution.exchange_instrument_ids if resolution else ()
        if provider == ALL_SERIES_PROVIDER and isin and previous_isin and previous_isin != isin:
            if (
                len(event_instrument_ids) == 1
                and previous_instrument_id == event_instrument_ids[0]
                and ex_instrument_id == event_instrument_ids[0]
            ):
                row["previous_bar_identity_match"] = "event_instrument_id_and_series"
            else:
                row["audit_status"] = "ambiguous_market_identity"
                row["interpretation"] = (
                    "Predecessor ISIN differs from the exact ex-date ISIN and "
                    "no matching event-scoped exchange instrument ID confirms it."
                )
                rows.append(row)
                continue
        elif provider == ALL_SERIES_PROVIDER and previous_isin == isin and isin:
            row["previous_bar_identity_match"] = "isin_and_series"
        elif provider == ALL_SERIES_PROVIDER:
            row["previous_bar_identity_match"] = method
        else:
            row["previous_bar_identity_match"] = "provider_symbol_dataset"
        if (
            provider == ALL_SERIES_PROVIDER
            and row["observed_nse_sessions_since_previous_bar"] is not None
            and int(row["observed_nse_sessions_since_previous_bar"]) > MAX_PREVIOUS_SESSION_GAP
        ):
            row["audit_status"] = "stale_previous_bar"
            row["interpretation"] = (
                "The latest identity-eligible predecessor is separated from the "
                "ex-date by more than one published NSE CM session; it is retained "
                "as diagnostic evidence but is not used for price-ratio review."
            )
            rows.append(row)
            continue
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
            "previous_bar_selection": "latest eligible predecessor strictly before ex-date",
            "predecessor_freshness": "stale when more than one locally observed published NSE CM session occurs after the predecessor through the ex-date; one or fewer observed sessions is not proof of complete calendar coverage",
            "session_calendar_source": "dates represented by local nse_cm_all_series date partitions",
            "different_predecessor_isin": "accepted only when the exact ex-date Bhavcopy row confirms the single exchange instrument ID retained by that event exact-date resolution; ID and series must match on the predecessor row",
            "ex_date_reporting": "exact ex-date evidence is populated independently before predecessor availability is evaluated",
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
        "previous_bar_symbol", "previous_bar_series", "previous_bar_isin",
        "previous_bar_identity_match", "previous_close",
        "ex_date_symbol", "ex_date_series", "ex_date_isin", "ex_date_open",
        "ex_date_high", "ex_date_low", "ex_date_close", "ex_date_volume",
        "calendar_days_from_previous_bar", "observed_nse_sessions_since_previous_bar",
        "previous_bar_freshness_status", "observed_open_previous_close_ratio",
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


def run_corporate_action_adjustment_comparison(
    actions_path: Path,
    resolutions_path: Path,
    data_dir: Path,
    output_dir: Path,
    baseline_provider: str = "tejhq",
    candidate_provider: str = ALL_SERIES_PROVIDER,
) -> dict[str, object]:
    """Run both providers against identical actions/resolutions and compare outcomes."""
    actions = read_corporate_actions_csv(actions_path)
    resolutions = read_corporate_action_resolution_csv(resolutions_path)
    baseline_rows, baseline_summary = build_corporate_action_adjustment_audit(
        actions, resolutions, data_dir, baseline_provider
    )
    candidate_rows, candidate_summary = build_corporate_action_adjustment_audit(
        actions, resolutions, data_dir, candidate_provider
    )
    write_corporate_action_adjustment_audit(
        baseline_rows, baseline_summary, output_dir / baseline_provider
    )
    write_corporate_action_adjustment_audit(
        candidate_rows, candidate_summary, output_dir / candidate_provider
    )
    baseline_by_id = {str(row["event_id"]): row for row in baseline_rows}
    candidate_by_id = {str(row["event_id"]): row for row in candidate_rows}
    comparison_rows: list[dict[str, object]] = []
    transitions: dict[str, int] = {}
    recovered: dict[str, int] = {}
    for event_id, baseline in baseline_by_id.items():
        candidate = candidate_by_id.get(event_id)
        if candidate is None:
            continue
        old_status = str(baseline["audit_status"])
        new_status = str(candidate["audit_status"])
        transition = f"{old_status} -> {new_status}"
        transitions[transition] = transitions.get(transition, 0) + 1
        if old_status in {"missing_symbol_dataset", "missing_series_dataset", "missing_ex_date_bar"} and new_status == "ready_for_review":
            recovered[old_status] = recovered.get(old_status, 0) + 1
        comparison_rows.append({
            "event_id": event_id,
            "symbol": baseline["symbol"],
            "series": baseline["series"],
            "isin": baseline["isin"],
            "ex_date": baseline["ex_date"],
            "baseline_provider": baseline_provider,
            "baseline_status": old_status,
            "candidate_provider": candidate_provider,
            "candidate_status": new_status,
            "candidate_identity_match": candidate.get("market_identity_match", ""),
            "baseline_previous_bar_date": baseline.get("previous_bar_date", ""),
            "candidate_previous_bar_date": candidate.get("previous_bar_date", ""),
            "candidate_previous_bar_identity_match": candidate.get("previous_bar_identity_match", ""),
            "candidate_observed_nse_sessions_since_previous_bar": candidate.get("observed_nse_sessions_since_previous_bar"),
            "candidate_previous_bar_freshness_status": candidate.get("previous_bar_freshness_status", "unavailable"),
            "baseline_close_ratio_deviation_pct": baseline.get("close_ratio_deviation_pct"),
            "candidate_close_ratio_deviation_pct": candidate.get("close_ratio_deviation_pct"),
            "newly_ready_for_review": (
                old_status != "ready_for_review" and new_status == "ready_for_review"
            ),
        })
    output_dir.mkdir(parents=True, exist_ok=True)
    comparison_path = output_dir / "provider_comparison.csv"
    fields = list(comparison_rows[0]) if comparison_rows else [
        "event_id", "symbol", "series", "isin", "ex_date",
        "baseline_provider", "baseline_status", "candidate_provider",
        "candidate_status", "candidate_identity_match",
        "baseline_previous_bar_date", "candidate_previous_bar_date",
        "candidate_previous_bar_identity_match",
        "candidate_observed_nse_sessions_since_previous_bar",
        "candidate_previous_bar_freshness_status",
        "baseline_close_ratio_deviation_pct", "candidate_close_ratio_deviation_pct",
        "newly_ready_for_review",
    ]
    with comparison_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(comparison_rows)
    summary: dict[str, object] = {
        "baseline_provider": baseline_provider,
        "candidate_provider": candidate_provider,
        "total_compared_events": len(comparison_rows),
        "baseline_audit_status_counts": baseline_summary["audit_status_counts"],
        "candidate_audit_status_counts": candidate_summary["audit_status_counts"],
        "status_transitions": dict(sorted(transitions.items())),
        "recovered_to_ready_for_review_by_baseline_status": dict(sorted(recovered.items())),
        "newly_ready_for_review": sum(
            bool(row["newly_ready_for_review"]) for row in comparison_rows
        ),
        "comparison_csv": str(comparison_path),
        "policy": {
            "same_corporate_actions_and_resolutions": True,
            "raw_ohlcv_modified": False,
            "provider_prices_mixed": False,
            "ratio_deviations_are_diagnostic_only": True,
        },
    }
    (output_dir / "comparison_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return summary
