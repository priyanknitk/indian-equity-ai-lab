"""Return-blind EQ membership, observation, and supplied evidence diagnostics."""

import json
import math
from collections import Counter
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

import polars as pl

from indian_equity_ai.reference.point_in_time_universe import read_exact_mii_membership
from indian_equity_ai.reference.swing_calendar import (
    SESSION_KINDS,
    VERDICT_BLOCKED,
    CalendarAudit,
    audit_swing_calendar,
)
from indian_equity_ai.reference.swing_instrument_class import (
    read_instrument_class_maps_by_date,
)
from indian_equity_ai.reference.swing_versions import (
    AuditMode,
    EvidenceKind,
    audit_versions,
    evidence_sha256,
    load_evidence_versions,
)

DECISION_EVIDENCE: tuple[EvidenceKind, ...] = (
    "mii", "bhavcopy", "instrument_class", "corporate_actions", "costs", "benchmark",
)
OPEN_EVIDENCE: tuple[EvidenceKind, ...] = ("opening_restrictions", "opening_capacity")
BAR_FIELDS = ("open", "high", "low", "close", "volume", "turnover")
LIQUIDITY_SESSIONS = 20


def _bar_index(path: Path, day: date) -> dict[str, list[dict]]:
    frame = pl.read_parquet(
        path, columns=["date", "series", "isin", "symbol", "exchange_instrument_id", *BAR_FIELDS],
        hive_partitioning=False,
    )
    if frame.filter(pl.col("date").is_null() | (pl.col("date") != day)).height:
        raise ValueError(f"NSE CM partition has rows outside {day}: {path.name}")
    index: dict[str, list[dict]] = {}
    for row in frame.filter((pl.col("series") == "EQ") & pl.col("isin").is_not_null()).to_dicts():
        index.setdefault(row["isin"], []).append(row)
    return index


def _bar_status(
    index: dict[str, list[dict]] | None, member: dict, *, opening: bool = False
) -> str:
    if not all(member[key] for key in ("isin", "symbol_at_decision", "exchange_instrument_id")):
        return "unknown_exact_identity"
    if index is None:
        return "missing_partition"
    rows = index.get(member["isin"], [])
    if not rows:
        return "absent_bar"
    if len(rows) != 1:
        return "conflict_bar"
    row = rows[0]
    if (row["symbol"], row["exchange_instrument_id"]) != (
        member["symbol_at_decision"], member["exchange_instrument_id"]
    ):
        return "identity_mismatch"
    fields = ("open", "volume") if opening else BAR_FIELDS
    if not all(
        row[field] is not None and math.isfinite(row[field]) and row[field] > 0
        for field in fields
    ):
        return "invalid_bar"
    if not opening and not (
        row["low"] <= min(row["open"], row["close"])
        <= max(row["open"], row["close"]) <= row["high"]
    ):
        return "invalid_bar"
    return "observed_open_only" if opening else "observed_bar"


def _prior_sessions(calendar: CalendarAudit) -> dict[str, list[str]]:
    result = {}
    recent = []
    for row in calendar["days"]:
        if row["kind"] is None:
            recent.clear()
        elif row["kind"] in SESSION_KINDS:
            result[row["date"]] = recent[-LIQUIDITY_SESSIONS:]
            recent.append(row["date"])
    return result


def _classification_status(
    classes_by_date: dict[date, dict[tuple[str, str], str]] | None,
    day: date,
    member: dict,
) -> str:
    if classes_by_date is None:
        return "unverified"
    day_classes = classes_by_date.get(day)
    if day_classes is None:
        return "missing_snapshot"
    isin = str(member.get("isin") or "").strip().upper()
    instrument_id = str(member.get("exchange_instrument_id") or "").strip()
    if not isin or not instrument_id:
        return "unknown_exact_identity"
    value = day_classes.get((isin, instrument_id))
    if value is None:
        return "missing_classification"
    return "ordinary_share" if value == "ordinary_share" else f"non_ordinary:{value}"


def audit_swing_evidence(
    data_dir: Path,
    status_file: Path,
    start: date,
    end: date,
    *,
    calendar_file: Path | None = None,
    evidence_file: Path | None = None,
    instrument_class_file: Path | None = None,
    mode: AuditMode = "historical",
) -> dict[str, object]:
    """Audit source gaps; supplied attestations never qualify a strategy run."""
    calendar = audit_swing_calendar(data_dir, start, end, calendar_file)
    evidence_hash, versions = load_evidence_versions(evidence_file)
    status_hash = evidence_sha256(status_file)
    class_hash = (
        evidence_sha256(instrument_class_file) if instrument_class_file is not None else None
    )
    classes_by_date = (
        read_instrument_class_maps_by_date(instrument_class_file, start, end)
        if instrument_class_file is not None
        else None
    )
    exact_members = read_exact_mii_membership(status_file, start, end, ("EQ",))
    schedule = {row["date"]: row for row in calendar["days"]}
    prior_sessions = _prior_sessions(calendar)
    partition_hashes = {}
    for row in calendar["days"]:
        if row["partition"] is not None and row["kind"] != "closed":
            path = data_dir / row["partition"]
            partition_hashes[row["partition"]] = evidence_sha256(path)

    @lru_cache(maxsize=LIQUIDITY_SESSIONS + 2)
    def bars(day_key: str) -> dict[str, list[dict]] | None:
        partition = schedule[day_key]["partition"]
        if partition is None or schedule[day_key]["kind"] == "closed":
            return None
        return _bar_index(data_dir / partition, date.fromisoformat(day_key))

    coverage = []
    decision_rows = []
    opening_rows = []
    for key, row in schedule.items():
        day = date.fromisoformat(key)
        members = exact_members.get(day)
        if row["kind"] == "closed" or (
            row["kind"] is None and row["partition"] is None and members is None
        ):
            continue
        next_day = row["next_scheduled_session_in_range"]
        opening_at = schedule[next_day]["open_at"] if next_day else None
        cutoff = datetime.fromisoformat(row["cutoff_at"]) if row["cutoff_at"] else None
        opening = datetime.fromisoformat(opening_at) if opening_at else None
        decision_versions = {
            kind: audit_versions(versions.get((kind, day), {}), cutoff, mode)
            for kind in DECISION_EVIDENCE
        }
        opening_versions = {
            kind: audit_versions(
                versions.get((kind, date.fromisoformat(next_day)), {}) if next_day else {},
                opening, mode,
            )
            for kind in OPEN_EVIDENCE
        }
        counts: Counter = Counter()
        market_counts: Counter = Counter()
        current_bars = bars(key)
        history = [bars(day_key) for day_key in prior_sessions.get(key, [])]
        open_bars = bars(next_day) if next_day else None
        if members is not None:
            for member in members.sort("canonical_identity").to_dicts():
                state = member["membership_status"]
                counts[state] += 1
                market_status = _bar_status(current_bars, member)
                seen = sum(_bar_status(index, member) == "observed_bar" for index in history)
                eligible = state == "eligible"
                if eligible:
                    market_counts[market_status] += 1
                identity = {
                    field: member[field] for field in (
                        "canonical_identity", "isin", "series",
                        "symbol_at_decision", "exchange_instrument_id",
                    )
                }
                decision_rows.append({
                    "decision_date": key,
                    **identity,
                    "membership_status": state,
                    "membership_reason": member["eligibility_reason"],
                    "membership_source": member["source_url"],
                    "market_status": market_status,
                    "classification_status": _classification_status(classes_by_date, day, member),
                    "observed_prior_sessions": seen,
                    "scheduled_prior_sessions_in_range": len(history),
                    "liquidity_window_status": (
                        "observed_unqualified" if seen == LIQUIDITY_SESSIONS else "incomplete"
                    ),
                    "blocking_reasons": ["source_and_cutoff_qualification_required"],
                    "decision_usable": False,
                })
                if eligible:
                    opening_rows.append({
                        "decision_date": key,
                        **identity,
                        "scheduled_open_date": next_day,
                        "market_status": _bar_status(open_bars, member, opening=True)
                        if next_day else "unknown_next_session",
                        "restriction_status": "unverified",
                        "capacity_status": "unverified",
                        "blocking_reasons": ["opening_evidence_qualification_required"],
                        "open_usable": False,
                    })
        coverage.append({
            "decision_date": key,
            "scheduled_open_date": next_day,
            "status_snapshot": "exact_date_observed" if members is not None else "missing",
            "eligible_members": counts["eligible"] if members is not None else None,
            "membership_counts": dict(sorted(counts.items())),
            "eligible_market_status_counts": dict(sorted(market_counts.items())),
            "decision_versions": decision_versions,
            "opening_versions": opening_versions,
        })

    inputs_payload: dict[str, object] = {
        "evidence_manifest_sha256": evidence_hash,
        "mii_status_sha256": status_hash,
        "partition_sha256": dict(sorted(partition_hashes.items())),
    }
    if class_hash is not None:
        inputs_payload["instrument_class_sha256"] = class_hash

    return {
        "schema_version": 1,
        "scope": "return_blind_evidence_audit",
        "mode": mode,
        "verdict": VERDICT_BLOCKED,
        "blocking_reasons": sorted({
            *calendar["blocking_reasons"], "source_and_cutoff_qualification_required",
        }),
        "calendar": calendar,
        "inputs": inputs_payload,
        "coverage": coverage,
        "decision_rows": decision_rows,
        "opening_rows": opening_rows,
    }


def write_swing_evidence_audit(result: dict[str, object], output_file: Path) -> None:
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with output_file.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
