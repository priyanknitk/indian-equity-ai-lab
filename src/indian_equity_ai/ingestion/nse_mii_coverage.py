"""Batch ingestion and event-date coverage audit for NSE CM MII snapshots."""

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from indian_equity_ai.ingestion.nse_security_master import (
    NSE_ALL_REPORTS_URL,
    read_nse_security_master_csv,
)
from indian_equity_ai.reference.corporate_actions import CorporateAction
from indian_equity_ai.reference.security_identity import (
    IdentityObservation,
    SecurityStatusObservation,
)


@dataclass(frozen=True, slots=True)
class MiiSnapshotManifestEntry:
    """One explicitly dated local NSE MII snapshot."""

    path: Path
    observation_date: date
    source_url: str = NSE_ALL_REPORTS_URL


@dataclass(frozen=True, slots=True)
class MiiBatchImportResult:
    """Aggregated result of importing a manifest of dated MII snapshots."""

    identity_observations: list[IdentityObservation]
    status_observations: list[SecurityStatusObservation]
    snapshot_summaries: list[dict[str, object]]
    skipped_rows: int
    duplicate_rows: int
    warnings: list[str]


def read_mii_snapshot_manifest(path: Path) -> list[MiiSnapshotManifestEntry]:
    """Read a manifest with explicit file_path, observation_date and source_url.

    Relative file paths are resolved relative to the manifest's directory.
    Snapshot dates are never inferred from filenames or filesystem metadata.
    """
    entries: list[MiiSnapshotManifestEntry] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = {"file_path", "observation_date"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"MII snapshot manifest missing columns: {sorted(missing)}")
        seen_dates: set[date] = set()
        for line_number, row in enumerate(reader, start=2):
            raw_path = (row.get("file_path") or "").strip()
            raw_date = (row.get("observation_date") or "").strip()
            if not raw_path or not raw_date:
                raise ValueError(
                    f"MII snapshot manifest line {line_number}: "
                    "file_path and observation_date are required"
                )
            try:
                observation_date = date.fromisoformat(raw_date)
            except ValueError as exc:
                raise ValueError(
                    f"MII snapshot manifest line {line_number}: "
                    f"invalid observation_date {raw_date!r}"
                ) from exc
            if observation_date in seen_dates:
                raise ValueError(
                    f"MII snapshot manifest contains duplicate date: {observation_date}"
                )
            seen_dates.add(observation_date)
            source_url = (row.get("source_url") or "").strip() or NSE_ALL_REPORTS_URL
            snapshot_path = Path(raw_path)
            if not snapshot_path.is_absolute():
                snapshot_path = path.parent / snapshot_path
            if not snapshot_path.is_file():
                raise FileNotFoundError(
                    f"MII snapshot manifest line {line_number}: file not found: "
                    f"{snapshot_path}"
                )
            entries.append(MiiSnapshotManifestEntry(
                path=snapshot_path,
                observation_date=observation_date,
                source_url=source_url,
            ))
    if not entries:
        raise ValueError("MII snapshot manifest contains no snapshots")
    return sorted(entries, key=lambda item: item.observation_date)


def import_nse_mii_snapshot_manifest(
    manifest_path: Path,
    retrieved_at: datetime | None = None,
) -> MiiBatchImportResult:
    """Import every explicitly dated snapshot listed in a manifest."""
    retrieval_time = retrieved_at or datetime.now(UTC)
    identities: list[IdentityObservation] = []
    statuses: list[SecurityStatusObservation] = []
    snapshot_summaries: list[dict[str, object]] = []
    warnings: list[str] = []
    skipped_rows = 0
    duplicate_rows = 0
    seen_identity_ids: set[str] = set()
    seen_status_ids: set[tuple[date, str, str, str, str, str | None]] = set()

    for entry in read_mii_snapshot_manifest(manifest_path):
        result = read_nse_security_master_csv(
            entry.path,
            entry.observation_date,
            retrieved_at=retrieval_time,
            source_url=entry.source_url,
        )
        identity_count = 0
        for item in result.identity_observations:
            if item.observation_id in seen_identity_ids:
                duplicate_rows += 1
                continue
            seen_identity_ids.add(item.observation_id)
            identities.append(item)
            identity_count += 1
        status_count = 0
        for item in result.status_observations:
            key = (
                item.observation_date, item.exchange, item.segment, item.symbol,
                item.series, item.isin,
            )
            if key in seen_status_ids:
                continue
            seen_status_ids.add(key)
            statuses.append(item)
            status_count += 1
        skipped_rows += result.skipped_rows
        duplicate_rows += result.duplicate_rows
        warnings.extend(
            f"{entry.observation_date}: {warning}" for warning in result.warnings
        )
        snapshot_summaries.append({
            "observation_date": entry.observation_date.isoformat(),
            "source_file": entry.path.name,
            "source_url": entry.source_url,
            "identity_rows": identity_count,
            "status_rows": status_count,
            "skipped_rows": result.skipped_rows,
            "duplicate_rows": result.duplicate_rows,
        })

    return MiiBatchImportResult(
        identity_observations=identities,
        status_observations=statuses,
        snapshot_summaries=snapshot_summaries,
        skipped_rows=skipped_rows,
        duplicate_rows=duplicate_rows,
        warnings=warnings,
    )


def build_nse_mii_corporate_action_coverage(
    actions: list[CorporateAction],
    observations: list[IdentityObservation],
) -> tuple[list[dict[str, object]], dict[str, object]]:
    """Audit exact ex-date MII coverage without resolving corporate actions."""
    mii_observations = [
        item for item in observations
        if item.exchange == "NSE"
        and item.segment == "CM"
        and item.source == "NSE CM MII Security File"
    ]
    snapshot_dates = {item.observation_date for item in mii_observations}
    exact_keys: dict[tuple[date, str, str], set[str | None]] = defaultdict(set)
    for item in mii_observations:
        exact_keys[(item.observation_date, item.symbol, item.series)].add(item.isin)
    rows: list[dict[str, object]] = []
    status_counts: Counter[str] = Counter()
    series_counts: dict[str, Counter[str]] = defaultdict(Counter)
    year_counts: dict[str, Counter[str]] = defaultdict(Counter)
    event_dates: set[date] = set()

    for action in actions:
        event_dates.add(action.ex_date)
        series = action.series or ""
        if not series:
            status = "missing_action_series"
            observed_isin = None
        elif action.ex_date not in snapshot_dates:
            status = "no_mii_snapshot_on_ex_date"
            observed_isin = None
        else:
            observed_isins = exact_keys.get(
                (action.ex_date, action.symbol, series), set()
            )
            non_empty_isins = {value for value in observed_isins if value}
            observed_isin = next(iter(non_empty_isins)) if len(non_empty_isins) == 1 else None
            if not observed_isins:
                status = "symbol_series_not_in_ex_date_snapshot"
            elif len(non_empty_isins) > 1:
                status = "conflicting_mii_identity_observations"
            elif action.isin and non_empty_isins and action.isin not in non_empty_isins:
                status = "isin_mismatch"
            else:
                status = "exact_symbol_series_match"

        row = {
            "event_id": action.event_id,
            "symbol": action.symbol,
            "series": series,
            "action_type": action.action_type,
            "ex_date": action.ex_date.isoformat(),
            "year": str(action.ex_date.year),
            "action_isin": action.isin or "",
            "mii_observed_isin": observed_isin or "",
            "mii_snapshot_available": action.ex_date in snapshot_dates,
            "coverage_status": status,
        }
        rows.append(row)
        status_counts[status] += 1
        series_counts[series or "(missing)"][status] += 1
        year_counts[str(action.ex_date.year)][status] += 1

    covered_event_dates = sorted(event_dates & snapshot_dates)
    missing_event_dates = sorted(event_dates - snapshot_dates)

    def nested_counts(values: dict[str, Counter[str]]) -> dict[str, dict[str, int]]:
        return {
            key: dict(sorted(counter.items()))
            for key, counter in sorted(values.items())
        }

    exact_matches = status_counts["exact_symbol_series_match"]
    summary: dict[str, object] = {
        "total_corporate_actions": len(actions),
        "mii_snapshot_dates": [day.isoformat() for day in sorted(snapshot_dates)],
        "mii_snapshot_date_count": len(snapshot_dates),
        "corporate_action_ex_date_count": len(event_dates),
        "corporate_action_ex_dates_with_mii_snapshot": [
            day.isoformat() for day in covered_event_dates
        ],
        "corporate_action_ex_dates_without_mii_snapshot": [
            day.isoformat() for day in missing_event_dates
        ],
        "corporate_action_ex_date_coverage_ratio": (
            len(covered_event_dates) / len(event_dates) if event_dates else 0.0
        ),
        "exact_symbol_series_matches": exact_matches,
        "exact_symbol_series_match_ratio": (
            exact_matches / len(actions) if actions else 0.0
        ),
        "coverage_status_counts": dict(sorted(status_counts.items())),
        "series_status_counts": nested_counts(series_counts),
        "year_status_counts": nested_counts(year_counts),
        "policy": {
            "resolution_modified": False,
            "nearest_date_matching": False,
            "inferred_validity_intervals": False,
            "current_snapshot_used_as_historical_evidence": False,
        },
    }
    return rows, summary


def write_mii_snapshot_manifest_summary(
    snapshot_summaries: list[dict[str, object]],
    skipped_rows: int,
    duplicate_rows: int,
    warnings: list[str],
    path: Path,
) -> None:
    """Write a deterministic summary of batch snapshot ingestion."""
    path.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        "snapshot_count": len(snapshot_summaries),
        "snapshot_dates": [
            item["observation_date"] for item in snapshot_summaries
        ],
        "identity_rows": sum(int(item["identity_rows"]) for item in snapshot_summaries),
        "status_rows": sum(int(item["status_rows"]) for item in snapshot_summaries),
        "skipped_rows": skipped_rows,
        "duplicate_rows": duplicate_rows,
        "snapshots": snapshot_summaries,
        "warnings": warnings,
    }
    path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\\n", encoding="utf-8")


def write_nse_mii_coverage_csv(rows: list[dict[str, object]], path: Path) -> None:
    """Write one exact-date MII coverage result per corporate action."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "event_id", "symbol", "series", "action_type", "ex_date", "year",
        "action_isin", "mii_observed_isin", "mii_snapshot_available",
        "coverage_status",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_nse_mii_coverage_summary(
    summary: dict[str, object], path: Path
) -> None:
    """Write the MII event-date coverage summary."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\\n", encoding="utf-8")
