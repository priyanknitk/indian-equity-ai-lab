"""Return-blind reconciliation and versioned authoring of NSE CM calendars."""

import csv
import hashlib
import io
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated, Literal, TypedDict
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from indian_equity_ai.ingestion.nse_cm import PROVIDER

IST = ZoneInfo("Asia/Kolkata")
FIELDS = ("date", "kind", "open_at", "close_at", "cutoff_at", "source_ref")
SESSION_KINDS = {"regular", "special"}
VERDICT_BLOCKED = "BLOCKED_NO_ESTIMATE"
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
WeekdayName = Literal[
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
]
WEEKDAY_TO_INT: dict[str, int] = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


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


class HolidayNotice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    date: date
    source_ref: Reference


class SpecialSessionNotice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    date: date
    open_at: Reference
    close_at: Reference
    cutoff_at: Reference | None = None
    source_ref: Reference

    def to_calendar_day(self) -> CalendarDay:
        opening = _local_instant(self.open_at, self.date, "open_at")
        close = _local_instant(self.close_at, self.date, "close_at")
        cutoff = _local_instant(self.cutoff_at or "", self.date, "cutoff_at")
        return _validated_day(self.date, "special", opening, close, cutoff, self.source_ref)


class CalendarAmendmentNotice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    date: date
    kind: Literal["regular", "special", "closed"]
    open_at: Reference | None = None
    close_at: Reference | None = None
    cutoff_at: Reference | None = None
    source_ref: Reference

    def to_calendar_day(self) -> CalendarDay:
        opening = _local_instant(self.open_at or "", self.date, "open_at")
        close = _local_instant(self.close_at or "", self.date, "close_at")
        cutoff = _local_instant(self.cutoff_at or "", self.date, "cutoff_at")
        return _validated_day(self.date, self.kind, opening, close, cutoff, self.source_ref)


class CalendarNoticeSpec(BaseModel):
    """Explicit exchange-notice schedule spec without weekday or file inference."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    timezone: Literal["Asia/Kolkata"] = "Asia/Kolkata"
    start: date
    end: date
    regular_open: time
    regular_close: time
    regular_cutoff: time | None = None
    regular_source_ref: Reference
    closed_weekdays: tuple[WeekdayName, ...]
    closed_weekdays_source_ref: Reference | None = None
    holidays: tuple[HolidayNotice, ...] = ()
    special_sessions: tuple[SpecialSessionNotice, ...] = ()
    amendments: tuple[CalendarAmendmentNotice, ...] = ()

    @model_validator(mode="after")
    def validate_schedule(self) -> "CalendarNoticeSpec":
        if self.start > self.end:
            raise ValueError("Calendar spec start must be on or before end")
        for label, value in (
            ("regular_open", self.regular_open),
            ("regular_close", self.regular_close),
            ("regular_cutoff", self.regular_cutoff),
        ):
            if value is not None and value.tzinfo is not None:
                raise ValueError(f"{label} must be a local Asia/Kolkata wall time without offset")
        if self.regular_open >= self.regular_close:
            raise ValueError("regular_open must be before regular_close")
        if self.regular_cutoff is not None and self.regular_cutoff <= self.regular_close:
            raise ValueError("regular_cutoff must be after regular_close")
        if len(set(self.closed_weekdays)) != len(self.closed_weekdays):
            raise ValueError("closed_weekdays cannot contain duplicates")
        if self.closed_weekdays and self.closed_weekdays_source_ref is None:
            raise ValueError("closed_weekdays_source_ref is required when closed_weekdays is set")
        holiday_dates = set()
        for holiday in self.holidays:
            if not self.start <= holiday.date <= self.end:
                raise ValueError(f"Holiday outside spec range: {holiday.date}")
            if holiday.date in holiday_dates:
                raise ValueError(f"Duplicate holiday date: {holiday.date}")
            holiday_dates.add(holiday.date)
        special_dates = set()
        for special in self.special_sessions:
            if not self.start <= special.date <= self.end:
                raise ValueError(f"Special session outside spec range: {special.date}")
            if special.date in special_dates:
                raise ValueError(f"Duplicate special session date: {special.date}")
            if special.date in holiday_dates:
                raise ValueError(
                    f"Date {special.date} appears in both holidays and special_sessions; "
                    "resolve overrides via amendments"
                )
            special.to_calendar_day()
            special_dates.add(special.date)
        for amendment in self.amendments:
            if not self.start <= amendment.date <= self.end:
                raise ValueError(f"Amendment outside spec range: {amendment.date}")
            amendment.to_calendar_day()
        return self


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


def _validated_day(
    day: date,
    kind: str,
    opening: datetime | None,
    close: datetime | None,
    cutoff: datetime | None,
    source_ref: str,
) -> CalendarDay:
    del day
    if kind not in SESSION_KINDS | {"closed"} or not source_ref:
        raise ValueError("Expected regular, special, or closed and a source reference")
    if kind == "closed":
        if any(value is not None for value in (opening, close, cutoff)):
            raise ValueError("Closed dates cannot have session times")
    elif opening is None or close is None or opening >= close:
        raise ValueError("Sessions require open_at before close_at")
    elif cutoff is not None and cutoff <= close:
        raise ValueError("cutoff_at must be after close_at")
    return CalendarDay(kind, opening, close, cutoff, source_ref)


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
            opening, close, cutoff = (
                _local_instant(row[field], day, field)
                for field in ("open_at", "close_at", "cutoff_at")
            )
            calendar[day] = _validated_day(day, kind, opening, close, cutoff, source_ref)
        except ValueError as exc:
            raise ValueError(f"Calendar line {reader.line_num}: {exc}") from exc
    return calendar


def read_swing_calendar(path: Path) -> dict[date, CalendarDay]:
    """Read and strictly validate an independently supplied NSE CM calendar CSV."""
    return _read_calendar(path.read_bytes())


def compile_swing_calendar_spec(spec_path: Path) -> dict[date, CalendarDay]:
    """Compile an explicit exchange-notice JSON spec into a gap-free calendar."""
    spec = CalendarNoticeSpec.model_validate_json(spec_path.read_bytes())
    closed_weekday_ints = {WEEKDAY_TO_INT[name] for name in spec.closed_weekdays}
    holidays = {item.date: item for item in spec.holidays}
    specials = {item.date: item for item in spec.special_sessions}
    calendar: dict[date, CalendarDay] = {}
    for offset in range((spec.end - spec.start).days + 1):
        day = spec.start + timedelta(days=offset)
        if day in specials:
            calendar[day] = specials[day].to_calendar_day()
        elif day in holidays:
            calendar[day] = CalendarDay("closed", None, None, None, holidays[day].source_ref)
        elif day.weekday() in closed_weekday_ints:
            assert spec.closed_weekdays_source_ref is not None
            calendar[day] = CalendarDay(
                "closed", None, None, None, spec.closed_weekdays_source_ref
            )
        else:
            opening = datetime.combine(day, spec.regular_open, IST)
            close = datetime.combine(day, spec.regular_close, IST)
            cutoff = (
                datetime.combine(day, spec.regular_cutoff, IST)
                if spec.regular_cutoff is not None
                else None
            )
            calendar[day] = _validated_day(
                day, "regular", opening, close, cutoff, spec.regular_source_ref
            )
    for amendment in spec.amendments:
        calendar[amendment.date] = amendment.to_calendar_day()
    return calendar


def compose_swing_calendar(
    *,
    spec_path: Path | None = None,
    base_paths: Sequence[Path] = (),
    amendment_paths: Sequence[Path] = (),
    start: date | None = None,
    end: date | None = None,
    min_sessions: int | None = None,
    require_cutoffs: bool = False,
) -> dict[date, CalendarDay]:
    """Compose disjoint calendar inputs and apply ordered dated amendments."""
    if spec_path is None and not base_paths:
        raise ValueError("Supply a --spec notice JSON and/or at least one --base calendar CSV")
    calendar: dict[date, CalendarDay] = {}
    if spec_path is not None:
        calendar.update(compile_swing_calendar_spec(spec_path))
    for path in base_paths:
        rows = read_swing_calendar(path)
        overlap = sorted(set(calendar) & set(rows))
        if overlap:
            raise ValueError(
                f"Overlapping base calendar dates in {path.name}: "
                + ", ".join(day.isoformat() for day in overlap[:5])
            )
        calendar.update(rows)
    for path in amendment_paths:
        rows = read_swing_calendar(path)
        calendar.update(rows)
    if not calendar:
        raise ValueError("Composed calendar contains no civil dates")
    if start is not None and end is not None and start > end:
        raise ValueError("start must be on or before end")
    window_start = start or min(calendar)
    window_end = end or max(calendar)
    if window_start > window_end:
        raise ValueError("Calendar window start must be on or before end")
    filtered = {
        day: value for day, value in sorted(calendar.items())
        if window_start <= day <= window_end
    }
    missing = [
        (window_start + timedelta(days=offset)).isoformat()
        for offset in range((window_end - window_start).days + 1)
        if window_start + timedelta(days=offset) not in filtered
    ]
    if missing:
        raise ValueError(
            "Composed calendar has undocumented civil dates: "
            + ", ".join(missing[:10])
            + (" ..." if len(missing) > 10 else "")
        )
    sessions = [day for day, value in filtered.items() if value.kind in SESSION_KINDS]
    if min_sessions is not None and len(sessions) < min_sessions:
        raise ValueError(
            f"Composed calendar has {len(sessions)} sessions; requires at least {min_sessions}"
        )
    if require_cutoffs:
        unset = [day.isoformat() for day in sessions if filtered[day].cutoff_at is None]
        if unset:
            raise ValueError(
                "Composed calendar has sessions without explicit cutoffs: "
                + ", ".join(unset[:10])
            )
    return filtered


def format_swing_calendar_csv(calendar: dict[date, CalendarDay]) -> bytes:
    """Serialize a validated calendar deterministically with LF endings."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(FIELDS)
    for day in sorted(calendar):
        entry = calendar[day]
        writer.writerow([
            day.isoformat(),
            entry.kind,
            _iso(entry.open_at) or "",
            _iso(entry.close_at) or "",
            _iso(entry.cutoff_at) or "",
            entry.source_ref,
        ])
    return buffer.getvalue().encode("utf-8")


def write_swing_calendar(calendar: dict[date, CalendarDay], output_file: Path) -> str:
    """Write a canonical swing calendar CSV without overwriting existing files."""
    payload = format_swing_calendar_csv(calendar)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with output_file.open("xb") as handle:
        handle.write(payload)
    return hashlib.sha256(payload).hexdigest()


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
