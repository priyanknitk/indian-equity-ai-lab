"""Diagnostic coverage audit for unresolved corporate-action identity mappings.

This module reports nearby dated observations as diagnostic context only. It
never changes a resolution or treats a neighboring observation as validity
evidence.
"""

import csv
import json
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from indian_equity_ai.reference.corporate_action_resolution import (
    CorporateActionIdentityResolution,
)
from indian_equity_ai.reference.security_identity import IdentityObservation


def read_corporate_action_resolution_csv(
    path: Path,
) -> list[CorporateActionIdentityResolution]:
    """Read the resolver's canonical per-action CSV."""
    results = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            results.append(CorporateActionIdentityResolution(
                event_id=row["event_id"],
                symbol=row["symbol"],
                resolved_symbol=row["resolved_symbol"],
                series=row["series"],
                isin=row["isin"],
                action_type=row["action_type"],
                ex_date=date.fromisoformat(row["ex_date"]),
                resolution_status=row["resolution_status"],
                reason=row["reason"],
                evidence_sources=tuple(filter(None, row["evidence_sources"].split(";"))),
                evidence_source_urls=tuple(filter(None, row["evidence_source_urls"].split(";"))),
                exchange_instrument_ids=tuple(
                    filter(None, row["exchange_instrument_ids"].split(";"))
                ),
            ))
    return results


def _nearest_observation_dates(
    observations: list[IdentityObservation],
    symbol: str,
    series: str,
    ex_date: date,
) -> tuple[date | None, date | None]:
    matching_dates = {
        item.observation_date
        for item in observations
        if item.exchange == "NSE"
        and item.segment == "CM"
        and item.symbol == symbol
        and item.series == series
    }
    before = [day for day in matching_dates if day < ex_date]
    after = [day for day in matching_dates if day > ex_date]
    return (max(before) if before else None, min(after) if after else None)


def _gap_context(
    resolution: CorporateActionIdentityResolution,
    identity_observations: list[IdentityObservation],
    market_observations: list[IdentityObservation],
) -> dict[str, object]:
    symbol = resolution.resolved_symbol or resolution.symbol
    series = resolution.series
    day = resolution.ex_date

    def exact_match(observations: list[IdentityObservation]) -> bool:
        return any(
            item.observation_date == day
            and item.exchange == "NSE"
            and item.segment == "CM"
            and item.symbol == symbol
            and item.series == series
            for item in observations
        )

    mii_before, mii_after = _nearest_observation_dates(
        identity_observations, symbol, series, day
    )
    market_before, market_after = _nearest_observation_dates(
        market_observations, symbol, series, day
    )
    mii_exact = exact_match(identity_observations)
    market_exact = exact_match(market_observations)

    if mii_exact or market_exact:
        diagnostic = "exact_observation_present_in_audit_inputs"
    elif market_before and market_after:
        diagnostic = "market_observations_on_both_sides"
    elif market_before:
        diagnostic = "market_observation_before_only"
    elif market_after:
        diagnostic = "market_observation_after_only"
    elif mii_before and mii_after:
        diagnostic = "mii_observations_on_both_sides"
    elif mii_before:
        diagnostic = "mii_observation_before_only"
    elif mii_after:
        diagnostic = "mii_observation_after_only"
    else:
        diagnostic = "no_symbol_series_observations_in_audit_inputs"

    def iso(value: date | None) -> str:
        return value.isoformat() if value else ""

    return {
        "diagnostic_category": diagnostic,
        "mii_exact_symbol_series_observation": mii_exact,
        "market_exact_symbol_series_observation": market_exact,
        "mii_previous_observation_date": iso(mii_before),
        "mii_previous_calendar_days": (day - mii_before).days if mii_before else "",
        "mii_next_observation_date": iso(mii_after),
        "mii_next_calendar_days": (mii_after - day).days if mii_after else "",
        "market_previous_observation_date": iso(market_before),
        "market_previous_calendar_days": (
            (day - market_before).days if market_before else ""
        ),
        "market_next_observation_date": iso(market_after),
        "market_next_calendar_days": (
            (market_after - day).days if market_after else ""
        ),
    }


def build_corporate_action_identity_gap_audit(
    resolutions: list[CorporateActionIdentityResolution],
    identity_observations: list[IdentityObservation],
    market_observations: list[IdentityObservation],
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Build row-level and aggregate diagnostics without changing resolutions."""
    unresolved = [
        item for item in resolutions
        if item.resolution_status.startswith("unresolved_")
    ]
    rows: list[dict[str, object]] = []
    status_counts: Counter[str] = Counter()
    series_counts: dict[str, Counter[str]] = defaultdict(Counter)
    action_type_counts: dict[str, Counter[str]] = defaultdict(Counter)
    year_counts: dict[str, Counter[str]] = defaultdict(Counter)
    symbol_counts: Counter[str] = Counter()
    diagnostic_counts: Counter[str] = Counter()

    for item in unresolved:
        context = _gap_context(item, identity_observations, market_observations)
        row = {
            "event_id": item.event_id,
            "symbol": item.symbol,
            "resolved_symbol": item.resolved_symbol,
            "series": item.series,
            "isin": item.isin,
            "action_type": item.action_type,
            "ex_date": item.ex_date.isoformat(),
            "year": str(item.ex_date.year),
            "resolution_status": item.resolution_status,
            "reason": item.reason,
            **context,
        }
        rows.append(row)
        status_counts[item.resolution_status] += 1
        series_counts[item.series or "(missing)"][item.resolution_status] += 1
        action_type_counts[item.action_type][item.resolution_status] += 1
        year_counts[str(item.ex_date.year)][item.resolution_status] += 1
        symbol_counts[item.symbol] += 1
        diagnostic_counts[str(context["diagnostic_category"])] += 1

    mii_dates = sorted({
        item.observation_date.isoformat() for item in identity_observations
    })
    market_dates = sorted({
        item.observation_date.isoformat() for item in market_observations
    })

    def nested_counts(values: dict[str, Counter[str]]) -> dict[str, dict[str, int]]:
        return {
            key: dict(sorted(counter.items()))
            for key, counter in sorted(values.items())
        }

    summary: dict[str, object] = {
        "total_resolutions": len(resolutions),
        "unresolved_actions": len(unresolved),
        "distinct_unresolved_symbols": len(symbol_counts),
        "status_counts": dict(sorted(status_counts.items())),
        "series_status_counts": nested_counts(series_counts),
        "action_type_status_counts": nested_counts(action_type_counts),
        "year_status_counts": nested_counts(year_counts),
        "diagnostic_category_counts": dict(sorted(diagnostic_counts.items())),
        "top_unresolved_symbols": [
            {"symbol": symbol, "actions": count}
            for symbol, count in symbol_counts.most_common(20)
        ],
        "audit_input_coverage": {
            "identity_observation_dates": mii_dates,
            "identity_observation_date_count": len(mii_dates),
            "market_observation_first_date": market_dates[0] if market_dates else None,
            "market_observation_last_date": market_dates[-1] if market_dates else None,
            "market_observation_date_count": len(market_dates),
            "identity_observation_rows": len(identity_observations),
            "market_observation_rows": len(market_observations),
        },
        "policy": {
            "resolution_modified": False,
            "neighboring_observations_are_resolution_evidence": False,
            "nearest_dates_are_diagnostic_only": True,
            "inferred_validity_intervals": False,
        },
    }
    return rows, summary


def write_corporate_action_identity_gap_audit(
    rows: list[dict[str, object]], path: Path
) -> None:
    """Write deterministic row-level gap diagnostics."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0]) if rows else [
        "event_id", "symbol", "resolved_symbol", "series", "isin", "action_type",
        "ex_date", "year", "resolution_status", "reason", "diagnostic_category",
        "mii_exact_symbol_series_observation", "market_exact_symbol_series_observation",
        "mii_previous_observation_date", "mii_previous_calendar_days",
        "mii_next_observation_date", "mii_next_calendar_days",
        "market_previous_observation_date", "market_previous_calendar_days",
        "market_next_observation_date", "market_next_calendar_days",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_corporate_action_identity_gap_summary(
    summary: dict[str, object], path: Path
) -> None:
    """Write deterministic JSON gap-audit summary."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
