"""Build one conservative, evidence-qualified as-of swing snapshot."""

import csv
import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

from indian_equity_ai.reference.point_in_time_universe import read_exact_mii_membership
from indian_equity_ai.reference.swing_calendar import (
    SESSION_KINDS,
    CalendarDay,
    audit_swing_calendar,
    read_swing_calendar,
)
from indian_equity_ai.reference.swing_instrument_class import (
    InstrumentClassValidationError,
    read_instrument_class_map,
)
from indian_equity_ai.reference.swing_versions import (
    AuditMode,
    EvidenceKind,
    audit_versions,
    evidence_sha256,
    load_evidence_versions,
)
from indian_equity_ai.swing.contracts import Snapshot

PROVIDER = "nse_cm_all_series"
REQUIRED_EVIDENCE: tuple[EvidenceKind, ...] = (
    "mii",
    "bhavcopy",
    "instrument_class",
    "corporate_actions",
)


class SnapshotBlocked(RuntimeError):
    """Raised when an as-of scan lacks required point-in-time evidence."""


@dataclass(frozen=True, slots=True)
class SnapshotInputs:
    snapshot: Snapshot
    as_of: date
    next_session: date
    sessions: tuple[date, ...]
    members: pl.DataFrame
    bars: dict[date, pl.DataFrame]
    classes: dict[tuple[str, str], str]
    actions_path: Path
    resolutions_path: Path


def _partition(data_dir: Path, day: date) -> Path:
    return (
        data_dir
        / f"provider={PROVIDER}"
        / "interval=1d"
        / f"year={day.year}"
        / f"date={day.isoformat()}.parquet"
    )


def _load_calendar(path: Path) -> dict[date, CalendarDay]:
    try:
        return read_swing_calendar(path)
    except ValueError as exc:
        raise SnapshotBlocked(str(exc)) from exc


def _canonical_csv_hash(path: Path) -> str:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    payload = json.dumps(
        sorted(rows, key=lambda row: json.dumps(row, sort_keys=True)),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _canonical_frame_hash(frame: pl.DataFrame) -> str:
    payload = json.dumps(
        frame.sort(frame.columns).to_dicts(),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _canonical_calendar_slice_hash(
    calendar: dict[date, CalendarDay], first: date, last: date
) -> str:
    rows = [
        {
            "date": day.isoformat(),
            "kind": calendar[day].kind,
            "open_at": calendar[day].open_at.isoformat() if calendar[day].open_at else None,
            "close_at": calendar[day].close_at.isoformat() if calendar[day].close_at else None,
            "cutoff_at": calendar[day].cutoff_at.isoformat() if calendar[day].cutoff_at else None,
            "source_ref": calendar[day].source_ref,
        }
        for day in sorted(calendar)
        if first <= day <= last
    ]
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _canonical_classes_hash(classes: dict[tuple[str, str], str]) -> str:
    payload = json.dumps(
        sorted([isin, instrument_id, value] for (isin, instrument_id), value in classes.items()),
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _calendar_slice(
    calendar: dict[date, CalendarDay], as_of: date, required_sessions: int
) -> tuple[tuple[date, ...], date, datetime, str]:
    if as_of not in calendar or calendar[as_of].kind not in SESSION_KINDS:
        raise SnapshotBlocked(f"{as_of} is not a documented NSE session")
    sessions = sorted(
        day for day, row in calendar.items()
        if day <= as_of and row.kind in SESSION_KINDS
    )
    if len(sessions) < required_sessions:
        raise SnapshotBlocked(
            f"Calendar has fewer than {required_sessions} sessions through {as_of}"
        )
    selected = sessions[-required_sessions:]
    later = sorted(
        day for day, row in calendar.items()
        if day > as_of and row.kind in SESSION_KINDS
    )
    if not later:
        raise SnapshotBlocked("Calendar does not identify the next actual session")
    next_session = later[0]
    first = selected[0]
    missing_civil_dates = [
        (first + timedelta(days=offset)).isoformat()
        for offset in range((next_session - first).days + 1)
        if first + timedelta(days=offset) not in calendar
    ]
    if missing_civil_dates:
        raise SnapshotBlocked(
            "Calendar has undocumented civil dates: " + ", ".join(missing_civil_dates)
        )
    cutoff = calendar[as_of].cutoff_at
    if cutoff is None:
        raise SnapshotBlocked(f"Cutoff is unset for {as_of}")
    return tuple(selected), next_session, cutoff, calendar[as_of].source_ref


def _selected_evidence(
    versions: dict[tuple[EvidenceKind, date], dict],
    as_of: date,
    sessions: tuple[date, ...],
    cutoff: datetime,
    mode: AuditMode,
    expected_hashes: dict[EvidenceKind, str],
    prior_bhavcopy_hashes: dict[date, str],
) -> dict[str, str]:
    selected: dict[str, str] = {}
    for kind in REQUIRED_EVIDENCE:
        audit = audit_versions(versions.get((kind, as_of), {}), cutoff, mode)
        if audit["status"] != "timely_attested":
            raise SnapshotBlocked(
                f"Required {kind} evidence is not uniquely timely: {audit['status']}"
            )
        selected_hash = str(audit["selected_sha256"])
        if selected_hash != expected_hashes[kind]:
            raise SnapshotBlocked(
                f"Selected {kind} evidence does not match the scanner input"
            )
        selected[kind] = selected_hash
    if mode == "prospective":
        for day in sessions[:-1]:
            audit = audit_versions(versions.get(("bhavcopy", day), {}), cutoff, mode)
            if audit["status"] != "timely_attested":
                raise SnapshotBlocked(
                    f"Prospective bhavcopy capture evidence for prior session {day} "
                    f"is not uniquely timely by {as_of} cutoff: {audit['status']}"
                )
            selected_hash = str(audit["selected_sha256"])
            if selected_hash != prior_bhavcopy_hashes[day]:
                raise SnapshotBlocked(
                    f"Selected prospective bhavcopy evidence for {day} does not match "
                    "the local partition"
                )
            selected[f"bhavcopy:{day.isoformat()}"] = selected_hash
    return selected


def _read_classes(path: Path, as_of: date) -> dict[tuple[str, str], str]:
    try:
        return read_instrument_class_map(path, as_of)
    except InstrumentClassValidationError as exc:
        raise SnapshotBlocked(str(exc)) from exc


def _read_bars(path: Path, day: date) -> pl.DataFrame:
    if not path.is_file():
        raise SnapshotBlocked(f"Missing NSE CM partition: {path}")
    frame = pl.read_parquet(
        path,
        columns=[
            "date", "symbol", "series", "isin", "exchange_instrument_id",
            "open", "high", "low", "close", "volume", "turnover",
            "source_row_sha256",
        ],
        hive_partitioning=False,
    )
    unexpected = frame.filter(pl.col("date") != day)
    if not unexpected.is_empty():
        raise SnapshotBlocked(f"NSE CM partition has rows outside {day}: {path}")
    return frame.filter(pl.col("series") == "EQ")


def build_as_of_snapshot(
    as_of: date,
    data_dir: Path,
    status_file: Path,
    calendar_file: Path,
    evidence_file: Path,
    instrument_class_file: Path,
    actions_file: Path,
    resolutions_file: Path,
    *,
    required_sessions: int = 21,
    mode: AuditMode = "historical",
    require_complete_class_coverage: bool = False,
) -> SnapshotInputs:
    """Qualify the exact inputs and construct a 21-session raw-bar packet."""
    calendar = _load_calendar(calendar_file)
    sessions, next_session, cutoff, calendar_ref = _calendar_slice(
        calendar, as_of, required_sessions
    )
    calendar_audit = audit_swing_calendar(data_dir, sessions[0], as_of, calendar_file)
    if calendar_audit["verdict"] != "CALENDAR_MATCHED":
        raise SnapshotBlocked(
            "Calendar/partition preflight failed: "
            + ", ".join(calendar_audit["blocking_reasons"])
        )
    partition = _partition(data_dir, as_of)
    expected_hashes: dict[EvidenceKind, str] = {
        "mii": evidence_sha256(status_file),
        "bhavcopy": evidence_sha256(partition),
        "instrument_class": evidence_sha256(instrument_class_file),
        "corporate_actions": evidence_sha256(actions_file),
    }
    prior_bhavcopy_hashes = (
        {day: evidence_sha256(_partition(data_dir, day)) for day in sessions[:-1]}
        if mode == "prospective"
        else {}
    )
    _, versions = load_evidence_versions(evidence_file)
    selected = _selected_evidence(
        versions, as_of, sessions, cutoff, mode, expected_hashes, prior_bhavcopy_hashes
    )
    members = read_exact_mii_membership(status_file, as_of, as_of, ("EQ",)).get(as_of)
    if members is None or members.is_empty():
        raise SnapshotBlocked(f"No exact MII EQ status snapshot for {as_of}")
    classes = _read_classes(instrument_class_file, as_of)
    if require_complete_class_coverage:
        eligible = members.filter(pl.col("membership_status") == "eligible")
        unclassified = [
            f"{row['isin']}|{row['exchange_instrument_id']}|{row['symbol_at_decision']}"
            for row in eligible.sort("canonical_identity").iter_rows(named=True)
            if not row["isin"]
            or not row["exchange_instrument_id"]
            or (str(row["isin"]).upper(), str(row["exchange_instrument_id"])) not in classes
        ]
        if unclassified:
            raise SnapshotBlocked(
                f"Incomplete instrument-class coverage for {as_of}: "
                f"{len(unclassified)} eligible EQ members unclassified "
                f"(sample: {', '.join(unclassified[:5])})"
            )
    bars = {day: _read_bars(_partition(data_dir, day), day) for day in sessions}
    source_hashes = tuple(sorted({
        _canonical_calendar_slice_hash(calendar, sessions[0], next_session),
        _canonical_frame_hash(members),
        _canonical_classes_hash(classes),
        _canonical_csv_hash(actions_file),
        _canonical_csv_hash(resolutions_file),
        *(_canonical_frame_hash(frame) for frame in bars.values()),
    }))
    identity_material = "\n".join([
        as_of.isoformat(),
        calendar_ref,
        *source_hashes,
        str(required_sessions),
    ])
    snapshot_id = (
        f"snapshot-{as_of.isoformat()}-{hashlib.sha256(identity_material.encode()).hexdigest()}"
    )
    return SnapshotInputs(
        snapshot=Snapshot(
            snapshot_id=snapshot_id,
            session=as_of,
            cutoff=cutoff,
            calendar_version=calendar_ref,
            source_hashes=source_hashes,
            evidence_version_hashes=dict(selected),
            evidence_status="complete",
        ),
        as_of=as_of,
        next_session=next_session,
        sessions=tuple(sessions),
        members=members,
        bars=bars,
        classes=classes,
        actions_path=actions_file,
        resolutions_path=resolutions_file,
    )
