"""Return-blind reconciliation of NSE CM calendar evidence and local partitions."""

import csv
import hashlib
import io
import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TypedDict
from zoneinfo import ZoneInfo

from indian_equity_ai.ingestion.nse_cm import PROVIDER

IST = ZoneInfo("Asia/Kolkata")
FIELDS = ("date", "kind", "open_at", "close_at", "cutoff_at", "source_ref")
SESSION_KINDS = {"regular", "special"}
VERDICT_BLOCKED = "BLOCKED_NO_ESTIMATE"


class CalendarAuditDay(TypedDict):
    date: str
    kind: str | None
    source_ref: str | None
    open_at: str | None
    close_at: str | None
    cutoff_at: str | None
    cutoff_utc: str | None
    cutoff_status: str
    next_scheduled_session_in_range: str | None
    partition: str | None
    calendar_status: str


class CalendarAudit(TypedDict):
    schema_version: int
    scope: str
    exchange: str
    segment: str
    provider: str
    calendar_sha256: str | None
    start: str
    end: str
    status_counts: dict[str, int]
    documented_sessions: int
    expected_sessions: int | None
    observed_partitions: int
    missing_cutoffs: int
    blocking_reasons: list[str]
    verdict: str
    days: list[CalendarAuditDay]


@dataclass(frozen=True, slots=True)
class CalendarDay:
    kind: str
    open_at: datetime | None
    close_at: datetime | None
    cutoff_at: datetime | None
    source_ref: str


def _local_instant(value: str, day: date, field: str) -> datetime | None:
    if not value:
        return None
    instant = datetime.fromisoformat(value)
    if (
        instant.date() != day
        or instant.utcoffset() != datetime.combine(day, datetime.min.time(), IST).utcoffset()
    ):
        raise ValueError(f"{field} must be on {day} with the Asia/Kolkata UTC offset")
    return instant.astimezone(IST)


def _read_calendar(payload: bytes) -> dict[date, CalendarDay]:
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig"), newline=""))
    if reader.fieldnames != list(FIELDS):
        raise ValueError(f"Calendar header must be: {','.join(FIELDS)}")
    calendar = {}
    for row in reader:
        try:
            if None in row or any(value is None for value in row.values()):
                raise ValueError("Expected one value per calendar column")
            day = date.fromisoformat(row["date"])
            kind = row["kind"]
            source_ref = row["source_ref"].strip()
            if day in calendar:
                raise ValueError(f"Duplicate calendar date: {day}")
            if kind not in SESSION_KINDS | {"closed"} or not source_ref:
                raise ValueError("Expected regular, special, or closed and a source reference")
            opening, close, cutoff = (
                _local_instant(row[field], day, field)
                for field in ("open_at", "close_at", "cutoff_at")
            )
            if kind == "closed":
                if any(value is not None for value in (opening, close, cutoff)):
                    raise ValueError("Closed dates cannot have session times")
            elif opening is None or close is None or opening >= close:
                raise ValueError("Sessions require open_at before close_at")
            elif cutoff is not None and cutoff <= close:
                raise ValueError("cutoff_at must be after close_at")
            calendar[day] = CalendarDay(kind, opening, close, cutoff, source_ref)
        except ValueError as exc:
            raise ValueError(f"Calendar line {reader.line_num}: {exc}") from exc
    return calendar


def _iso(instant: date | datetime | None) -> str | None:
    return instant.isoformat() if instant is not None else None


def audit_swing_calendar(
    data_dir: Path, start: date, end: date, calendar_file: Path | None = None
) -> CalendarAudit:
    """Check partition presence without interpreting any instrument or price rows."""
    if start > end:
        raise ValueError("start must be on or before end")
    if not data_dir.is_dir():
        raise FileNotFoundError(f"Market data directory not found: {data_dir}")
    payload = calendar_file.read_bytes() if calendar_file is not None else None
    calendar = _read_calendar(payload) if payload is not None else {}
    provider_prefix = Path(f"provider={PROVIDER}") / "interval=1d"
    rows: list[CalendarAuditDay] = []
    next_session = None
    # A missing calendar day breaks the successor chain; a missing file does not.
    for days_from_start in range((end - start).days, -1, -1):
        day = start + timedelta(days=days_from_start)
        session = calendar.get(day)
        partition = provider_prefix / f"year={day.year}" / f"date={day.isoformat()}.parquet"
        present = (data_dir / partition).is_file()
        successor = None
        if session is None:
            status, cutoff_status = "calendar_gap", "unknown"
            next_session = None
        elif session.kind == "closed":
            status = "unexpected_partition" if present else "closed"
            cutoff_status = "not_applicable"
        else:
            status = "matched_session" if present else "missing_partition"
            cutoff_status = "specified" if session.cutoff_at is not None else "cutoff_unset"
            successor, next_session = next_session, day
        rows.append({
            "date": day.isoformat(),
            "kind": session.kind if session else None,
            "source_ref": session.source_ref if session else None,
            "open_at": _iso(session.open_at) if session else None,
            "close_at": _iso(session.close_at) if session else None,
            "cutoff_at": _iso(session.cutoff_at) if session else None,
            "cutoff_utc": (
                _iso(session.cutoff_at.astimezone(UTC)) if session and session.cutoff_at else None
            ),
            "cutoff_status": cutoff_status,
            "next_scheduled_session_in_range": _iso(successor),
            "partition": partition.as_posix() if present else None,
            "calendar_status": status,
        })
    rows.reverse()
    counts = Counter(row["calendar_status"] for row in rows)
    missing_cutoffs = sum(row["cutoff_status"] == "cutoff_unset" for row in rows)
    documented_sessions = counts["matched_session"] + counts["missing_partition"]
    blockers = sorted(
        reason for reason in ("calendar_gap", "missing_partition", "unexpected_partition")
        if counts[reason]
    )
    if missing_cutoffs:
        blockers.append("cutoff_unset")
    if not documented_sessions:
        blockers.append("no_documented_sessions")
    return {
        "schema_version": 1,
        "scope": "calendar_and_partition_presence_only",
        "exchange": "NSE",
        "segment": "CM",
        "provider": PROVIDER,
        "calendar_sha256": hashlib.sha256(payload).hexdigest() if payload is not None else None,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "status_counts": dict(sorted(counts.items())),
        "documented_sessions": documented_sessions,
        "expected_sessions": None if counts["calendar_gap"] else documented_sessions,
        "observed_partitions": sum(row["partition"] is not None for row in rows),
        "missing_cutoffs": missing_cutoffs,
        "blocking_reasons": blockers,
        "verdict": VERDICT_BLOCKED if blockers else "CALENDAR_MATCHED",
        "days": rows,
    }


def write_swing_calendar_audit(result: CalendarAudit, output_file: Path) -> None:
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with output_file.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
