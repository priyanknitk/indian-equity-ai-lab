"""Exact-date corporate-action identity resolution and audit reporting."""

import csv
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from indian_equity_ai.reference.corporate_actions import CorporateAction
from indian_equity_ai.reference.security_identity import (
    IdentityObservation,
    SymbolTransition,
    resolve_symbol_at_date,
)

RESOLUTION_FIELDS = [
    "event_id", "symbol", "resolved_symbol", "series", "isin", "action_type",
    "ex_date", "resolution_status", "reason", "evidence_sources",
    "evidence_source_urls", "exchange_instrument_ids",
]


@dataclass(frozen=True, slots=True)
class CorporateActionIdentityResolution:
    """Resolution result for one action, retaining explicit evidence and failure reason."""

    event_id: str
    symbol: str
    resolved_symbol: str
    series: str
    isin: str
    action_type: str
    ex_date: date
    resolution_status: str
    reason: str
    evidence_sources: tuple[str, ...] = ()
    evidence_source_urls: tuple[str, ...] = ()
    exchange_instrument_ids: tuple[str, ...] = ()


def _source_class(source: str) -> str:
    normalized = source.strip().casefold()
    if normalized in {"tejhq", "nse_bhavcopy"}:
        return "market_observation"
    if "mii" in normalized or "security file" in normalized:
        return "identity_observation"
    return "identity_observation"


def resolve_corporate_action_identities(
    actions: list[CorporateAction],
    observations: list[IdentityObservation],
    transitions: list[SymbolTransition] | None = None,
) -> list[CorporateActionIdentityResolution]:
    """Resolve actions using exact-date, exact-series identity evidence only.

    No market-bar requirement, nearest-date fallback, or inferred validity interval
    is used. A missing series is never guessed, even when an ISIN is supplied.
    """
    transition_list = transitions or []
    results: list[CorporateActionIdentityResolution] = []

    for action in actions:
        series = action.series or ""
        resolved_symbol = action.symbol
        status = ""
        reason = ""
        matches: list[IdentityObservation] = []

        if not series:
            status = "unresolved_missing_series"
            reason = "Corporate action has no series; exact identity requires series."
        else:
            try:
                resolved_symbol = resolve_symbol_at_date(
                    action.symbol, action.ex_date, transition_list
                )
            except ValueError as exc:
                status = "unresolved_ambiguous_transition"
                reason = str(exc)

            if not status:
                matches = [
                    item for item in observations
                    if item.observation_date == action.ex_date
                    and item.exchange == "NSE"
                    and item.segment == "CM"
                    and item.symbol == resolved_symbol
                    and item.series == series
                ]
                if action.isin:
                    matches = [item for item in matches if item.isin == action.isin]

                observed_isins = {item.isin for item in matches if item.isin}
                if len(observed_isins) > 1:
                    status = "unresolved_conflicting_exact_identity"
                    reason = (
                        "Exact-date symbol/series observations contain multiple ISINs: "
                        + ", ".join(sorted(observed_isins))
                    )
                elif not matches:
                    same_key = [
                        item for item in observations
                        if item.observation_date == action.ex_date
                        and item.exchange == "NSE"
                        and item.segment == "CM"
                        and item.symbol == resolved_symbol
                        and item.series == series
                    ]
                    if action.isin and same_key:
                        status = "unresolved_isin_mismatch"
                        reason = "Exact-date symbol/series evidence disagrees with action ISIN."
                    elif series != "EQ":
                        status = "unresolved_series_outside_eq_market_history"
                        reason = (
                            "No exact-date identity observation; this series is outside "
                            "the stored EQ market-history universe."
                        )
                    else:
                        status = "unresolved_no_exact_date_identity_evidence"
                        reason = (
                            "No exact-date identity observation for symbol and series; "
                            "a missing OHLCV bar is not identity evidence."
                        )
                else:
                    observed_isins = {item.isin for item in matches if item.isin}
                    if not observed_isins:
                        status = "unresolved_identity_missing_isin"
                        reason = "Exact-date identity observation exists but has no ISIN."
                    elif action.isin and observed_isins != {action.isin}:
                        status = "unresolved_isin_mismatch"
                        reason = "Exact-date identity evidence does not match action ISIN."
                    else:
                        sources = {_source_class(item.source) for item in matches}
                        if resolved_symbol != action.symbol:
                            status = "resolved_from_explicit_transition"
                            reason = (
                                f"Explicit NSE transition maps {action.symbol} to "
                                f"{resolved_symbol} on the action date."
                            )
                        elif sources == {"market_observation"}:
                            status = "resolved_from_exact_market_observation"
                            reason = "Exact-date symbol/series market identity observation."
                        else:
                            status = "resolved_from_exact_identity_observation"
                            reason = "Exact-date symbol/series identity observation."

        evidence_sources = tuple(sorted({item.source for item in matches}))
        evidence_urls = tuple(sorted({item.source_url for item in matches if item.source_url}))
        instrument_ids = tuple(sorted({
            item.exchange_instrument_id for item in matches
            if item.exchange_instrument_id
        }))
        results.append(CorporateActionIdentityResolution(
            event_id=action.event_id,
            symbol=action.symbol,
            resolved_symbol=resolved_symbol,
            series=series,
            isin=action.isin or (next(iter({m.isin for m in matches if m.isin}), "")),
            action_type=action.action_type,
            ex_date=action.ex_date,
            resolution_status=status,
            reason=reason,
            evidence_sources=evidence_sources,
            evidence_source_urls=evidence_urls,
            exchange_instrument_ids=instrument_ids,
        ))
    return results


def write_corporate_action_resolution_csv(
    resolutions: list[CorporateActionIdentityResolution], path: Path
) -> None:
    """Write one auditable resolution row per corporate action."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=RESOLUTION_FIELDS)
        writer.writeheader()
        for item in resolutions:
            row = asdict(item)
            row["ex_date"] = item.ex_date.isoformat()
            for field in ("evidence_sources", "evidence_source_urls", "exchange_instrument_ids"):
                row[field] = ";".join(row[field])
            writer.writerow(row)


def build_corporate_action_resolution_summary(
    resolutions: list[CorporateActionIdentityResolution],
) -> dict[str, object]:
    """Summarize resolution coverage by status, series, date, and evidence source."""
    status_counts = Counter(item.resolution_status for item in resolutions)
    series_counts: dict[str, Counter[str]] = defaultdict(Counter)
    date_counts: dict[str, Counter[str]] = defaultdict(Counter)
    source_counts: Counter[str] = Counter()
    for item in resolutions:
        series_counts[item.series or "(missing)"][item.resolution_status] += 1
        date_counts[item.ex_date.isoformat()][item.resolution_status] += 1
        source_counts.update(item.evidence_sources)

    return {
        "total_actions": len(resolutions),
        "resolved_actions": sum(
            count for status, count in status_counts.items()
            if status.startswith("resolved_")
        ),
        "unresolved_actions": sum(
            count for status, count in status_counts.items()
            if status.startswith("unresolved_")
        ),
        "status_counts": dict(sorted(status_counts.items())),
        "series_status_counts": {
            key: dict(sorted(value.items()))
            for key, value in sorted(series_counts.items())
        },
        "date_status_counts": {
            key: dict(sorted(value.items()))
            for key, value in sorted(date_counts.items())
        },
        "evidence_source_counts": dict(sorted(source_counts.items())),
        "policy": {
            "date_matching": "exact only",
            "series_required": True,
            "market_bar_required": False,
            "nearest_date_fallback": False,
            "inferred_validity_intervals": False,
        },
    }


def write_corporate_action_resolution_summary(
    summary: dict[str, object], path: Path
) -> None:
    """Write deterministic JSON summary."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
