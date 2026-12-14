"""Return-blind swing evidence-readiness audit and source qualification packager.

Enumerates exact blockers across ST-02 (diagnostic scan), ST-04..06 (modeled
execution and confirmatory evaluation), and ST-07 (supervised paper operation),
audits which existing local datasets can or cannot contribute to a real scan,
and emits deterministic qualification checklists and manifest templates.
"""

import hashlib
import json
import shutil
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

from indian_equity_ai.ingestion.nse_cm import PROVIDER
from indian_equity_ai.reference.corporate_action_gap_audit import (
    read_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_actions import read_corporate_actions_csv
from indian_equity_ai.reference.point_in_time_universe import read_exact_mii_membership
from indian_equity_ai.reference.swing_archive import (
    HistoricalArchiveError,
    verify_historical_bhavcopy_archive,
)
from indian_equity_ai.reference.swing_calendar import (
    SESSION_KINDS,
    VERDICT_BLOCKED,
    CalendarDay,
    audit_swing_calendar,
    read_swing_calendar,
)
from indian_equity_ai.reference.swing_capture import (
    MANIFEST_FILENAME,
    CaptureError,
    resolve_timely_artifact,
    verify_capture_store,
)
from indian_equity_ai.reference.swing_instrument_class import (
    CANONICAL_INSTRUMENT_CLASSES,
    InstrumentClassValidationError,
    validate_instrument_class_csv,
)
from indian_equity_ai.reference.swing_versions import (
    AuditMode,
    EvidenceKind,
    audit_versions,
    evidence_sha256,
    load_evidence_versions,
)

ST02_REQUIRED_EVIDENCE: tuple[EvidenceKind, ...] = (
    "mii",
    "bhavcopy",
    "instrument_class",
    "corporate_actions",
)
ST04_OPEN_EVIDENCE: tuple[EvidenceKind, ...] = (
    "opening_restrictions",
    "opening_capacity",
)
ST04_DECISION_EVIDENCE: tuple[EvidenceKind, ...] = (
    "costs",
    "benchmark",
)
VERDICT_READY_SCAN = "READY_FOR_DIAGNOSTIC_SCAN"

QUALIFICATION_QUESTIONS: tuple[str, ...] = (
    "Are internal research, local storage, derived model inputs and redacted reports permitted?",
    (
        "Is redistribution, publication of row-level facts, model training or provider transfer "
        "prohibited?"
    ),
    (
        "What original payload version and release time is available, and can each historical "
        "correction be obtained separately?"
    ),
    (
        "Are release timestamps publication attestations or only file-generation or retrieval "
        "timestamps?"
    ),
    (
        "Does a historical product include exact ordinary-share/instrument classification and "
        "point-in-time identities, or only the current version?"
    ),
    (
        "Does opening data include executable quantity, auction volume, restrictions, circuit "
        "limits and tradability by phase? If not, name the separate source."
    ),
    "What are the retention, security, access-control and audit requirements?",
    "Can outputs be reproduced with a stable payload hash and schema version?",
    (
        "Are any web terms or systematic-access restrictions superseded by the proposed agreement, "
        "and through which licensed endpoint?"
    ),
)


def _partition_path(data_dir: Path, day: date) -> Path:
    return (
        data_dir
        / f"provider={PROVIDER}"
        / "interval=1d"
        / f"year={day.year}"
        / f"date={day.isoformat()}.parquet"
    )


def _partition_manifest_path(data_dir: Path, day: date) -> Path:
    return _partition_path(data_dir, day).with_suffix(".manifest.json")


def _inspect_bhavcopy_manifests(data_dir: Path, days: list[date]) -> dict[str, object]:
    present_partitions = 0
    manifests_read = 0
    retrieved_dates: set[str] = set()
    retrospective_sessions: list[str] = []
    for day in days:
        partition = _partition_path(data_dir, day)
        if partition.is_file():
            present_partitions += 1
        manifest_path = _partition_manifest_path(data_dir, day)
        if manifest_path.is_file():
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            manifests_read += 1
            retrieved_raw = str(payload.get("retrieved_at_utc") or "").strip()
            if retrieved_raw:
                retrieved_dates.add(retrieved_raw[:10])
                try:
                    retrieved_day = datetime.fromisoformat(retrieved_raw).date()
                except ValueError:
                    retrieved_day = None
                if retrieved_day is not None and retrieved_day > day:
                    retrospective_sessions.append(day.isoformat())
    return {
        "checked_sessions": len(days),
        "present_partitions": present_partitions,
        "sidecar_manifests_read": manifests_read,
        "unique_retrieved_dates_utc": sorted(retrieved_dates),
        "retrospective_retrieval_sessions_count": len(retrospective_sessions),
        "retrospective_retrieval_sample": retrospective_sessions[:5],
    }


def _inspect_mii_retrieval(status_file: Path, as_of: date) -> tuple[list[str], bool]:
    """Read optional retrieved_at timestamps for as_of without assuming they prove publication."""
    header = pl.scan_csv(status_file, n_rows=0).collect_schema().names()
    if "retrieved_at" not in header:
        return [], False
    rows = (
        pl.scan_csv(
            status_file,
            try_parse_dates=True,
            schema_overrides={"observation_date": pl.Date, "retrieved_at": pl.String},
        )
        .filter((pl.col("observation_date") == as_of) & (pl.col("series") == "EQ"))
        .select("retrieved_at")
        .unique()
        .collect()
    )
    retrieved_dates: set[str] = set()
    retrospective = False
    for raw in rows["retrieved_at"].to_list():
        text = str(raw or "").strip()
        if not text:
            continue
        retrieved_dates.add(text[:10])
        try:
            if datetime.fromisoformat(text).date() > as_of:
                retrospective = True
        except ValueError:
            pass
    return sorted(retrieved_dates), retrospective


def _inspect_calendar(
    calendar_file: Path | None,
    data_dir: Path,
    as_of: date,
    required_sessions: int,
) -> tuple[dict[str, object], dict[date, CalendarDay] | None, list[date], date | None, list[str]]:
    blockers: list[str] = []
    if calendar_file is None:
        blockers.append("missing_calendar_file")
        return {
            "status": "missing",
            "path": None,
            "sha256": None,
            "required_sessions": required_sessions,
            "documented_sessions_through_as_of": 0,
            "window_sessions": [],
            "next_session": None,
            "as_of_cutoff_at": None,
            "next_session_open_at": None,
            "civil_date_gaps": [],
            "partition_audit_verdict": None,
        }, None, [], None, blockers
    if not calendar_file.is_file():
        blockers.append("missing_calendar_file")
        return {
            "status": "missing",
            "path": calendar_file.as_posix(),
            "sha256": None,
            "required_sessions": required_sessions,
            "documented_sessions_through_as_of": 0,
            "window_sessions": [],
            "next_session": None,
            "as_of_cutoff_at": None,
            "next_session_open_at": None,
            "civil_date_gaps": [],
            "partition_audit_verdict": None,
        }, None, [], None, blockers

    calendar_sha = evidence_sha256(calendar_file)
    try:
        calendar = read_swing_calendar(calendar_file)
    except ValueError as exc:
        blockers.append("invalid_calendar_file")
        return {
            "status": "invalid",
            "path": calendar_file.as_posix(),
            "sha256": calendar_sha,
            "error": str(exc),
            "required_sessions": required_sessions,
            "documented_sessions_through_as_of": 0,
            "window_sessions": [],
            "next_session": None,
            "as_of_cutoff_at": None,
            "next_session_open_at": None,
            "civil_date_gaps": [],
            "partition_audit_verdict": None,
        }, None, [], None, blockers

    as_of_entry = calendar.get(as_of)
    if as_of_entry is None or as_of_entry.kind not in SESSION_KINDS:
        blockers.append("as_of_not_documented_session")
    elif as_of_entry.cutoff_at is None:
        blockers.append("cutoff_unset")

    prior_and_current = sorted(
        day for day, row in calendar.items()
        if day <= as_of and row.kind in SESSION_KINDS
    )
    if len(prior_and_current) < required_sessions:
        blockers.append("insufficient_calendar_sessions")
    selected = prior_and_current[-required_sessions:]

    later = sorted(
        day for day, row in calendar.items()
        if day > as_of and row.kind in SESSION_KINDS
    )
    next_session = later[0] if later else None
    if next_session is None:
        blockers.append("missing_next_session")

    gaps: list[str] = []
    if selected:
        span_start = selected[0]
        span_end = next_session or as_of
        gaps = [
            (span_start + timedelta(days=offset)).isoformat()
            for offset in range((span_end - span_start).days + 1)
            if span_start + timedelta(days=offset) not in calendar
        ]
        if gaps:
            blockers.append("calendar_civil_date_gap")

    partition_verdict: str | None = None
    partition_blockers: list[str] = []
    if selected and data_dir.is_dir():
        audit = audit_swing_calendar(data_dir, selected[0], as_of, calendar_file)
        partition_verdict = audit["verdict"]
        partition_blockers = list(audit["blocking_reasons"])
        if partition_verdict != "CALENDAR_MATCHED":
            blockers.extend(f"calendar_audit:{reason}" for reason in partition_blockers)
    elif not data_dir.is_dir():
        blockers.append("missing_data_dir")

    info: dict[str, object] = {
        "status": "valid" if not blockers else "blocked",
        "path": calendar_file.as_posix(),
        "sha256": calendar_sha,
        "required_sessions": required_sessions,
        "documented_sessions_through_as_of": len(prior_and_current),
        "window_sessions": [day.isoformat() for day in selected],
        "next_session": next_session.isoformat() if next_session else None,
        "as_of_cutoff_at": (
            as_of_entry.cutoff_at.isoformat()
            if as_of_entry is not None and as_of_entry.cutoff_at is not None
            else None
        ),
        "next_session_open_at": (
            calendar[next_session].open_at.isoformat()
            if next_session is not None and calendar[next_session].open_at is not None
            else None
        ),
        "civil_date_gaps": gaps,
        "partition_audit_verdict": partition_verdict,
        "partition_audit_blockers": partition_blockers,
    }
    return info, calendar, selected, next_session, blockers


def evaluate_swing_readiness(
    as_of: date,
    data_dir: Path,
    status_file: Path | None = None,
    *,
    calendar_file: Path | None = None,
    evidence_file: Path | None = None,
    capture_dir: Path | None = None,
    instrument_class_file: Path | None = None,
    actions_file: Path | None = None,
    resolutions_file: Path | None = None,
    required_sessions: int = 21,
    mode: AuditMode = "historical",
    require_complete_class_coverage: bool = True,
) -> dict[str, object]:
    """Audit real-data readiness and separate local vs external blockers."""
    if capture_dir is not None and evidence_file is not None:
        raise ValueError("Supply either capture_dir or evidence_file, not both")

    st02_blockers: list[str] = []
    st04_blockers: list[str] = []

    calendar_info, calendar, selected_sessions, next_session, cal_blockers = _inspect_calendar(
        calendar_file, data_dir, as_of, required_sessions
    )
    st02_blockers.extend(cal_blockers)

    cutoff = (
        calendar[as_of].cutoff_at
        if calendar is not None and as_of in calendar and calendar[as_of].kind in SESSION_KINDS
        else None
    )
    next_open = (
        calendar[next_session].open_at
        if calendar is not None and next_session is not None
        else None
    )

    capture_info: dict[str, object] | None = None
    effective_evidence_file = evidence_file
    if capture_dir is not None:
        try:
            summary = verify_capture_store(capture_dir)
            capture_info = {
                "status": "verified",
                "capture_dir": capture_dir.as_posix(),
                "receipt_count": summary.receipt_count,
                "head_receipt_hash": summary.head_receipt_hash,
                "manifest_sha256": summary.manifest_sha256,
                "sessions": list(summary.sessions),
                "counts_by_kind": summary.counts_by_kind,
            }
            effective_evidence_file = capture_dir / MANIFEST_FILENAME
            if cutoff is not None:
                if status_file is None:
                    try:
                        status_file = resolve_timely_artifact(
                            capture_dir, "mii", as_of, cutoff, mode
                        )
                    except CaptureError:
                        pass
                if instrument_class_file is None:
                    try:
                        instrument_class_file = resolve_timely_artifact(
                            capture_dir, "instrument_class", as_of, cutoff, mode
                        )
                    except CaptureError:
                        pass
                if actions_file is None:
                    try:
                        actions_file = resolve_timely_artifact(
                            capture_dir, "corporate_actions", as_of, cutoff, mode
                        )
                    except CaptureError:
                        pass
        except CaptureError as exc:
            capture_info = {
                "status": "invalid",
                "capture_dir": capture_dir.as_posix(),
                "error": str(exc),
            }
            st02_blockers.append("invalid_capture_store")

    evidence_sha: str | None = None
    versions: dict = {}
    evidence_error: str | None = None
    if effective_evidence_file is None or not effective_evidence_file.is_file():
        if mode == "prospective":
            st02_blockers.append("missing_evidence_manifest")
    else:
        try:
            evidence_sha, versions = load_evidence_versions(effective_evidence_file)
        except (OSError, ValueError) as exc:
            evidence_error = str(exc)
            st02_blockers.append("invalid_evidence_manifest")

    # Inspect Bhavcopy partitions and sidecar retrieval manifests.
    check_days = selected_sessions if selected_sessions else [as_of]
    bhavcopy_inspection = _inspect_bhavcopy_manifests(data_dir, check_days)
    as_of_partition = _partition_path(data_dir, as_of)
    as_of_partition_sha = evidence_sha256(as_of_partition) if as_of_partition.is_file() else None
    if as_of_partition_sha is None:
        st02_blockers.append("missing_as_of_bhavcopy_partition")

    # Inspect MII status file.
    mii_sha: str | None = None
    mii_info: dict[str, object]
    if status_file is None or not status_file.is_file():
        st02_blockers.append("missing_mii_status_file")
        mii_info = {
            "status": "missing",
            "path": status_file.as_posix() if status_file is not None else None,
            "sha256": None,
            "eligible_eq_members": None,
            "ineligible_eq_members": None,
        }
    else:
        mii_sha = evidence_sha256(status_file)
        members = read_exact_mii_membership(status_file, as_of, as_of, ("EQ",)).get(as_of)
        if members is None or members.is_empty():
            st02_blockers.append("missing_mii_exact_date_snapshot")
            mii_info = {
                "status": "missing_as_of_snapshot",
                "path": status_file.as_posix(),
                "sha256": mii_sha,
                "eligible_eq_members": None,
                "ineligible_eq_members": None,
            }
        else:
            eligible_count = members.filter(pl.col("membership_status") == "eligible").height
            mii_retrieved_dates, mii_retrospective = _inspect_mii_retrieval(status_file, as_of)
            mii_info = {
                "status": "exact_date_observed",
                "path": status_file.as_posix(),
                "sha256": mii_sha,
                "eligible_eq_members": eligible_count,
                "ineligible_eq_members": members.height - eligible_count,
                "retrieved_dates_utc": mii_retrieved_dates,
                "retrospective_retrieval": mii_retrospective,
            }

    # Inspect instrument-class file.
    class_sha: str | None = None
    class_info: dict[str, object]
    if instrument_class_file is None or not instrument_class_file.is_file():
        st02_blockers.append("missing_instrument_class_file")
        class_info = {
            "status": "missing",
            "path": (
                instrument_class_file.as_posix() if instrument_class_file is not None else None
            ),
            "sha256": None,
            "eq_rows": 0,
            "ordinary_share_rows": 0,
            "complete_mii_coverage": None,
        }
    else:
        class_sha = evidence_sha256(instrument_class_file)
        try:
            class_report = validate_instrument_class_csv(
                instrument_class_file,
                as_of=as_of,
                status_file=status_file if status_file and status_file.is_file() else None,
                require_complete_coverage=False,
            )
            coverage_row = class_report.mii_coverage[0] if class_report.mii_coverage else None
            if (
                require_complete_class_coverage
                and coverage_row is not None
                and not class_report.complete_mii_coverage
            ):
                st02_blockers.append("incomplete_instrument_class_coverage")
            class_info = {
                "status": (
                    "validated"
                    if not (
                        require_complete_class_coverage
                        and coverage_row is not None
                        and not class_report.complete_mii_coverage
                    )
                    else "incomplete_coverage"
                ),
                "path": instrument_class_file.as_posix(),
                "sha256": class_sha,
                "eq_rows": class_report.eq_rows,
                "ordinary_share_rows": class_report.eq_class_counts.get("ordinary_share", 0),
                "eq_class_counts": class_report.eq_class_counts,
                "complete_mii_coverage": class_report.complete_mii_coverage,
                "missing_mii_members": (
                    coverage_row.missing_mii_members if coverage_row is not None else None
                ),
                "missing_identities_sample": (
                    list(coverage_row.missing_identities[:10])
                    if coverage_row is not None
                    else []
                ),
            }
        except (OSError, InstrumentClassValidationError, ValueError) as exc:
            st02_blockers.append("invalid_instrument_class_file")
            class_info = {
                "status": "invalid",
                "path": instrument_class_file.as_posix(),
                "sha256": class_sha,
                "error": str(exc),
                "eq_rows": 0,
                "ordinary_share_rows": 0,
                "complete_mii_coverage": False,
            }

    # Inspect corporate actions and identity resolutions.
    actions_sha: str | None = None
    actions_info: dict[str, object]
    resolutions_info: dict[str, object]
    parsed_actions = []
    if actions_file is None or not actions_file.is_file():
        st02_blockers.append("missing_corporate_actions_file")
        actions_info = {
            "status": "missing",
            "path": actions_file.as_posix() if actions_file is not None else None,
            "sha256": None,
        }
    else:
        actions_sha = evidence_sha256(actions_file)
        try:
            parsed_actions = read_corporate_actions_csv(actions_file)
            ex_dates = [item.ex_date for item in parsed_actions]
            retrieved_on = sorted({
                item.retrieved_on.isoformat()
                for item in parsed_actions
                if item.retrieved_on is not None
            })
            window_start = selected_sessions[0] if selected_sessions else as_of
            min_ex = min(ex_dates) if ex_dates else None
            actions_info = {
                "status": "parsed",
                "path": actions_file.as_posix(),
                "sha256": actions_sha,
                "rows": len(parsed_actions),
                "min_ex_date": min_ex.isoformat() if min_ex else None,
                "max_ex_date": max(ex_dates).isoformat() if ex_dates else None,
                "retrieved_on_dates": retrieved_on,
                "retrospective_retrieval": any(
                    date.fromisoformat(day) > as_of for day in retrieved_on
                ),
                "covers_window_start": (
                    min_ex <= window_start if min_ex is not None else None
                ),
            }
        except (OSError, ValueError) as exc:
            st02_blockers.append("invalid_corporate_actions_file")
            actions_info = {
                "status": "invalid",
                "path": actions_file.as_posix(),
                "sha256": actions_sha,
                "error": str(exc),
            }

    if resolutions_file is None or not resolutions_file.is_file():
        st02_blockers.append("missing_corporate_action_resolutions_file")
        resolutions_info = {
            "status": "missing",
            "path": resolutions_file.as_posix() if resolutions_file is not None else None,
            "sha256": None,
        }
    else:
        resolutions_sha = evidence_sha256(resolutions_file)
        try:
            parsed_resolutions = read_corporate_action_resolution_csv(resolutions_file)
            res_by_id = {item.event_id: item for item in parsed_resolutions}
            window_start = selected_sessions[0] if selected_sessions else as_of
            window_eq_actions = [
                item for item in parsed_actions
                if item.series == "EQ" and window_start <= item.ex_date <= as_of
            ]
            unresolved_in_window = [
                item.event_id for item in window_eq_actions
                if item.event_id not in res_by_id
                or not res_by_id[item.event_id].resolution_status.startswith("resolved_")
            ]
            if unresolved_in_window:
                st02_blockers.append("unresolved_corporate_action_in_window")
            resolutions_info = {
                "status": "parsed",
                "path": resolutions_file.as_posix(),
                "sha256": resolutions_sha,
                "rows": len(parsed_resolutions),
                "window_eq_actions": len(window_eq_actions),
                "unresolved_window_eq_actions": len(unresolved_in_window),
            }
        except (OSError, ValueError) as exc:
            st02_blockers.append("invalid_corporate_action_resolutions_file")
            resolutions_info = {
                "status": "invalid",
                "path": resolutions_file.as_posix(),
                "sha256": resolutions_sha,
                "error": str(exc),
            }

    # Evaluate exact-version evidence for ST-02 (as_of + prospective 21-session bhavcopy window).
    expected_hashes: dict[EvidenceKind, str | None] = {
        "mii": mii_sha,
        "bhavcopy": as_of_partition_sha,
        "instrument_class": class_sha,
        "corporate_actions": actions_sha,
    }
    st02_evidence_status: dict[str, dict[str, object]] = {}
    historical_bhavcopy_assumption = False
    historical_assumptions: set[EvidenceKind] = set()
    historical_bhavcopy_errors: list[str] = []
    for kind in ST02_REQUIRED_EVIDENCE:
        if mode == "historical" and not versions.get((kind, as_of)):
            local_sha = expected_hashes[kind]
            historical_assumptions.add(kind)
            if kind != "bhavcopy":
                valid = local_sha is not None
                if kind == "instrument_class":
                    valid = class_info["status"] == "validated"
                elif kind == "mii":
                    valid = mii_info["status"] == "exact_date_observed"
                elif kind == "corporate_actions":
                    valid = (
                        actions_info["status"] == "parsed"
                        and resolutions_info["status"] == "parsed"
                    )
                if not valid:
                    st02_blockers.append(
                        f"historical_source_assumption_failed:{kind}"
                    )
                st02_evidence_status[kind] = {
                    "session": as_of.isoformat(),
                    "status": (
                        "historical_source_assumption"
                        if valid
                        else "historical_source_invalid"
                    ),
                    "selected_sha256": local_sha if valid else None,
                    "local_input_sha256": local_sha,
                    "hash_matches_local_input": valid,
                }
                continue
            verified = {}
            for day in selected_sessions:
                try:
                    archive = verify_historical_bhavcopy_archive(data_dir, day)
                except HistoricalArchiveError as exc:
                    historical_bhavcopy_errors.append(f"{day}:{exc}")
                    continue
                verified[day] = archive.target_sha256
            historical_bhavcopy_assumption = (
                len(verified) == len(selected_sessions)
                and local_sha is not None
                and verified.get(as_of) == local_sha
            )
            if not historical_bhavcopy_assumption:
                st02_blockers.append("historical_bhavcopy_archive_verification_failed")
            st02_evidence_status[kind] = {
                "session": as_of.isoformat(),
                "status": (
                    "historical_archive_assumption"
                    if historical_bhavcopy_assumption
                    else "archive_verification_failed"
                ),
                "selected_sha256": local_sha if historical_bhavcopy_assumption else None,
                "local_input_sha256": local_sha,
                "hash_matches_local_input": historical_bhavcopy_assumption,
                "verified_sessions": len(verified),
                "errors": historical_bhavcopy_errors[:5],
            }
            continue
        audit = audit_versions(versions.get((kind, as_of), {}), cutoff, mode)
        selected_sha = audit["selected_sha256"]
        local_sha = expected_hashes[kind]
        hash_matches = (
            selected_sha is not None and local_sha is not None and selected_sha == local_sha
        )
        if audit["status"] != "timely_attested":
            st02_blockers.append(f"evidence_not_timely:{kind}:{audit['status']}")
        elif local_sha is not None and not hash_matches:
            st02_blockers.append(f"evidence_hash_mismatch:{kind}")
        st02_evidence_status[kind] = {
            "session": as_of.isoformat(),
            "status": audit["status"],
            "selected_sha256": selected_sha,
            "local_input_sha256": local_sha,
            "hash_matches_local_input": hash_matches,
        }

    prospective_window_status: dict[str, object] = {
        "enforced": mode == "prospective",
        "required_sessions": required_sessions,
        "timely_sessions": 0,
        "missing_or_late_sessions": [],
        "hash_mismatched_sessions": [],
    }
    if selected_sessions:
        timely_window = 0
        missing_or_late: list[dict[str, str]] = []
        hash_mismatched: list[str] = []
        for day in selected_sessions:
            day_audit = audit_versions(versions.get(("bhavcopy", day), {}), cutoff, mode)
            part = _partition_path(data_dir, day)
            part_sha = evidence_sha256(part) if part.is_file() else None
            if day_audit["status"] != "timely_attested":
                missing_or_late.append({
                    "session": day.isoformat(),
                    "status": str(day_audit["status"]),
                })
            elif part_sha is not None and day_audit["selected_sha256"] != part_sha:
                hash_mismatched.append(day.isoformat())
            elif part_sha is not None:
                timely_window += 1
        prospective_window_status = {
            "enforced": mode == "prospective",
            "required_sessions": required_sessions,
            "checked_sessions": len(selected_sessions),
            "timely_sessions": timely_window,
            "missing_or_late_sessions": missing_or_late,
            "hash_mismatched_sessions": hash_mismatched,
        }
        if mode == "prospective" and (
            timely_window < required_sessions or missing_or_late or hash_mismatched
        ):
            st02_blockers.append("prospective_window_bhavcopy_incomplete")

    # Evaluate downstream ST-04..06 evidence kinds.
    st04_evidence_status: dict[str, dict[str, object]] = {}
    for kind in ST04_OPEN_EVIDENCE:
        target_day = next_session
        audit = audit_versions(
            versions.get((kind, target_day), {}) if target_day is not None else {},
            next_open,
            mode,
        )
        if audit["status"] != "timely_attested":
            st04_blockers.append(f"evidence_not_timely:{kind}:{audit['status']}")
        st04_evidence_status[kind] = {
            "session": target_day.isoformat() if target_day is not None else None,
            "bound_utc": audit["cutoff_utc"],
            "status": audit["status"],
            "selected_sha256": audit["selected_sha256"],
        }
    for kind in ST04_DECISION_EVIDENCE:
        audit = audit_versions(versions.get((kind, as_of), {}), cutoff, mode)
        if audit["status"] != "timely_attested":
            st04_blockers.append(f"evidence_not_timely:{kind}:{audit['status']}")
        st04_evidence_status[kind] = {
            "session": as_of.isoformat(),
            "bound_utc": audit["cutoff_utc"],
            "status": audit["status"],
            "selected_sha256": audit["selected_sha256"],
        }

    # Build explicit local dataset usability matrix (Mission Item 1).
    bhavcopy_usable_real = (
        st02_evidence_status["bhavcopy"]["status"]
        in {"timely_attested", "historical_archive_assumption"}
        and bool(st02_evidence_status["bhavcopy"]["hash_matches_local_input"])
        and (
            mode != "prospective"
            or "prospective_window_bhavcopy_incomplete" not in st02_blockers
        )
    )
    bhavcopy_reasons: list[str] = []
    if (
        bhavcopy_inspection["retrospective_retrieval_sessions_count"]
        and not historical_bhavcopy_assumption
    ):
        bhavcopy_reasons.append("retrospective_retrieval_without_publication_proof")
    if st02_evidence_status["bhavcopy"]["status"] not in {
        "timely_attested", "historical_archive_assumption"
    }:
        bhavcopy_reasons.append(f"as_of_evidence:{st02_evidence_status['bhavcopy']['status']}")
    if mode == "prospective" and "prospective_window_bhavcopy_incomplete" in st02_blockers:
        bhavcopy_reasons.append("prospective_window_bhavcopy_incomplete")

    mii_usable_real = (
        mii_info["status"] == "exact_date_observed"
        and st02_evidence_status["mii"]["status"]
        in {"timely_attested", "historical_source_assumption"}
        and bool(st02_evidence_status["mii"]["hash_matches_local_input"])
    )
    mii_reasons: list[str] = []
    if mii_info["status"] != "exact_date_observed":
        mii_reasons.append(f"status:{mii_info['status']}")
    if (
        mii_info.get("retrospective_retrieval")
        and "mii" not in historical_assumptions
    ):
        mii_reasons.append("retrospective_retrieval_without_publication_proof")
    if st02_evidence_status["mii"]["status"] not in {
        "timely_attested", "historical_source_assumption"
    }:
        mii_reasons.append(f"as_of_evidence:{st02_evidence_status['mii']['status']}")
    mii_structural_limits = [
        "cannot_supply_ordinary_share_class_sctytp_blank_and_sctytpflg_undocumented",
        "cannot_supply_pre_open_restrictions_or_opening_capacity",
    ]

    actions_usable_real = (
        actions_info["status"] == "parsed"
        and resolutions_info["status"] == "parsed"
        and st02_evidence_status["corporate_actions"]["status"]
        in {"timely_attested", "historical_source_assumption"}
        and bool(st02_evidence_status["corporate_actions"]["hash_matches_local_input"])
        and "unresolved_corporate_action_in_window" not in st02_blockers
    )
    actions_reasons: list[str] = []
    if (
        actions_info.get("retrospective_retrieval")
        and "corporate_actions" not in historical_assumptions
    ):
        actions_reasons.append("retrospective_retrieval_without_publication_proof")
    if st02_evidence_status["corporate_actions"]["status"] not in {
        "timely_attested", "historical_source_assumption"
    }:
        actions_reasons.append(
            f"as_of_evidence:{st02_evidence_status['corporate_actions']['status']}"
        )
    if "unresolved_corporate_action_in_window" in st02_blockers:
        actions_reasons.append("unresolved_corporate_action_in_window")

    class_usable_real = (
        class_info["status"] == "validated"
        and st02_evidence_status["instrument_class"]["status"]
        in {"timely_attested", "historical_source_assumption"}
        and bool(st02_evidence_status["instrument_class"]["hash_matches_local_input"])
    )
    class_reasons: list[str] = []
    if class_info["status"] != "validated":
        class_reasons.append(f"status:{class_info['status']}")
    if st02_evidence_status["instrument_class"]["status"] not in {
        "timely_attested", "historical_source_assumption"
    }:
        class_reasons.append(
            f"as_of_evidence:{st02_evidence_status['instrument_class']['status']}"
        )

    dataset_usability = {
        "nse_cm_all_series": {
            "can_contribute_to_offline_diagnostics": bhavcopy_inspection["present_partitions"] > 0,
            "can_contribute_to_real_scan": bhavcopy_usable_real,
            "details": bhavcopy_inspection,
            "reasons_cannot_contribute": sorted(set(bhavcopy_reasons)),
        },
        "nse_mii_security_status": {
            "can_contribute_to_offline_diagnostics": mii_info["status"] == "exact_date_observed",
            "can_contribute_to_real_scan": mii_usable_real,
            "details": mii_info,
            "structural_limitations": mii_structural_limits,
            "reasons_cannot_contribute": sorted(set(mii_reasons)),
        },
        "corporate_actions_and_resolutions": {
            "can_contribute_to_offline_diagnostics": (
                actions_info["status"] == "parsed" and resolutions_info["status"] == "parsed"
            ),
            "can_contribute_to_real_scan": actions_usable_real,
            "actions": actions_info,
            "resolutions": resolutions_info,
            "reasons_cannot_contribute": sorted(set(actions_reasons)),
        },
        "instrument_class": {
            "can_contribute_to_offline_diagnostics": class_info["status"] in {
                "validated", "incomplete_coverage",
            },
            "can_contribute_to_real_scan": class_usable_real,
            "details": class_info,
            "reasons_cannot_contribute": sorted(set(class_reasons)),
        },
        "tejhq": {
            "present_locally": (data_dir / "provider=tejhq").is_dir(),
            "can_contribute_to_offline_diagnostics": False,
            "can_contribute_to_real_scan": False,
            "reasons_cannot_contribute": ["alternate_provider_prohibited_by_sw_d01_st_d02"],
        },
        "nse_bhavcopy_legacy": {
            "present_locally": (data_dir / "provider=nse_bhavcopy").is_dir(),
            "can_contribute_to_offline_diagnostics": False,
            "can_contribute_to_real_scan": False,
            "reasons_cannot_contribute": [
                "legacy_symbol_partitioned_layout_not_canonical_nse_cm_all_series",
                "no_payload_level_publication_or_capture_receipts",
            ],
        },
    }

    st02_unique = sorted(set(st02_blockers))
    st04_unique = sorted({*st04_blockers, "frozen_st_d05_evaluation_protocol_required"})
    st02_ready = not st02_unique

    external_dependencies = [
        (
            "Verified NSE CM session/holiday/special-session calendar and amendment lineage "
            "covering >= 21 sessions plus next open."
        ),
        (
            "Payload-level publication attestations (historical) or authorized contemporaneous "
            "local capture feeds (prospective) for mii, bhavcopy, instrument_class, and "
            "corporate_actions."
        ),
        (
            "Authorized dated ordinary-share instrument_class source with documented class values "
            "(cannot infer from EQ series, ISIN, symbol, or MII SctyTpFlg)."
        ),
        (
            "Open-effective opening_restrictions and opening_capacity source for ST-04..06 modeled "
            "fills."
        ),
        (
            "Dated exchange/clearing/statutory fee and settlement schedule (costs) and licensed "
            "broad NSE total-return benchmark."
        ),
        (
            "Frozen ST-D05 evaluation protocol, completed ST-06 confirmatory evaluation, and "
            "human-signed PaperApproval before ST-07 paper mode."
        ),
    ]

    return {
        "schema_version": 1,
        "scope": "swing_evidence_readiness_audit",
        "as_of": as_of.isoformat(),
        "mode": mode,
        "required_sessions": required_sessions,
        "verdict": VERDICT_READY_SCAN if st02_ready else VERDICT_BLOCKED,
        "gates": {
            "st02_scan": {
                "ready": st02_ready,
                "verdict": VERDICT_READY_SCAN if st02_ready else VERDICT_BLOCKED,
                "blockers": st02_unique,
            },
            "st04_06_execution_eval": {
                "evidence_complete": st02_ready and not st04_blockers,
                "ready": False,
                "verdict": VERDICT_BLOCKED,
                "blockers": sorted({*st02_unique, *st04_unique}),
            },
            "st07_paper_operation": {
                "ready": False,
                "verdict": VERDICT_BLOCKED,
                "blockers": [
                    "human_signed_paper_approval_required",
                    "st06_positive_evaluation_required",
                ],
            },
        },
        "calendar": calendar_info,
        "capture_store": capture_info,
        "evidence_manifest": {
            "path": (
                effective_evidence_file.as_posix()
                if effective_evidence_file is not None
                else None
            ),
            "sha256": evidence_sha,
            "error": evidence_error,
            "st02_evidence": st02_evidence_status,
            "prospective_window_bhavcopy": prospective_window_status,
            "st04_06_evidence": st04_evidence_status,
        },
        "dataset_usability": dataset_usability,
        "external_dependencies_requiring_license_or_approval": external_dependencies,
    }


def build_qualification_templates(report: dict[str, object]) -> dict[str, object]:
    """Generate deterministic qualification checklists and strict schema templates."""
    as_of_str = str(report["as_of"])
    mode = str(report["mode"])
    calendar = report["calendar"]
    assert isinstance(calendar, dict)
    next_session_str = calendar.get("next_session") or "<REQUIRED:YYYY-MM-DD_NEXT_SESSION>"
    window_sessions = list(calendar.get("window_sessions") or [])
    evidence = report["evidence_manifest"]
    assert isinstance(evidence, dict)
    st02_ev = evidence["st02_evidence"]
    st04_ev = evidence["st04_06_evidence"]
    assert isinstance(st02_ev, dict) and isinstance(st04_ev, dict)

    receipt_placeholder = (
        {
            "capture": {
                "at": "<REQUIRED:ISO8601_WITH_OFFSET_AT_OR_BEFORE_CUTOFF>",
                "ref": "<REQUIRED:LOCAL_CAPTURE_RECEIPT_REF>",
            },
            "publication": None,
        }
        if mode == "prospective"
        else {
            "publication": {
                "at": "<REQUIRED:ISO8601_WITH_OFFSET_OFFICIAL_RELEASE_PROOF>",
                "ref": "<REQUIRED:OFFICIAL_PUBLICATION_RECEIPT_REF>",
            },
            "capture": None,
        }
    )

    template_versions: list[dict[str, object]] = []
    for kind in ST02_REQUIRED_EVIDENCE:
        template_versions.append({
            "kind": kind,
            "session": as_of_str,
            "source": f"<REQUIRED:AUTHORIZED_SOURCE_ID_FOR_{kind.upper()}>",
            "artifact": f"<REQUIRED:RELATIVE_LOCAL_PATH_TO_{kind.upper()}_ARTIFACT>",
            "sha256": "<REQUIRED:64_CHAR_LOWERCASE_SHA256>",
            "supersedes": None,
            **receipt_placeholder,
        })
    if mode == "prospective":
        prior_days = (
            [day for day in window_sessions if day != as_of_str]
            if len(window_sessions) > 1
            else ["<REQUIRED:PRIOR_SESSION_1_OF_20>", "<REQUIRED:PRIOR_SESSION_20_OF_20>"]
        )
        for day in prior_days:
            template_versions.append({
                "kind": "bhavcopy",
                "session": day,
                "source": "<REQUIRED:AUTHORIZED_SOURCE_ID_FOR_BHAVCOPY>",
                "artifact": f"<REQUIRED:RELATIVE_LOCAL_PATH_TO_BHAVCOPY_{day}>",
                "sha256": "<REQUIRED:64_CHAR_LOWERCASE_SHA256>",
                "supersedes": None,
                **receipt_placeholder,
            })
    for kind in ST04_OPEN_EVIDENCE:
        template_versions.append({
            "kind": kind,
            "session": next_session_str,
            "source": f"<REQUIRED:AUTHORIZED_SOURCE_ID_FOR_{kind.upper()}>",
            "artifact": f"<REQUIRED:RELATIVE_LOCAL_PATH_TO_{kind.upper()}_ARTIFACT>",
            "sha256": "<REQUIRED:64_CHAR_LOWERCASE_SHA256>",
            "supersedes": None,
            **receipt_placeholder,
        })
    for kind in ST04_DECISION_EVIDENCE:
        template_versions.append({
            "kind": kind,
            "session": as_of_str,
            "source": f"<REQUIRED:AUTHORIZED_SOURCE_ID_FOR_{kind.upper()}>",
            "artifact": f"<REQUIRED:RELATIVE_LOCAL_PATH_TO_{kind.upper()}_ARTIFACT>",
            "sha256": "<REQUIRED:64_CHAR_LOWERCASE_SHA256>",
            "supersedes": None,
            **receipt_placeholder,
        })

    evidence_template = {
        "schema_version": 1,
        "versions": template_versions,
    }

    calendar_spec_template = {
        "schema_version": 1,
        "timezone": "Asia/Kolkata",
        "start": "<REQUIRED:YYYY-MM-DD_FIRST_CIVIL_DATE>",
        "end": "<REQUIRED:YYYY-MM-DD_LAST_CIVIL_DATE_INCLUDING_NEXT_SESSION>",
        "regular_open": "09:15:00",
        "regular_close": "15:30:00",
        "regular_cutoff": "20:00:00",
        "regular_source_ref": "<REQUIRED:OFFICIAL_NSE_MARKET_TIMINGS_AND_HOLIDAY_CIRCULAR>",
        "closed_weekdays": ["saturday", "sunday"],
        "closed_weekdays_source_ref": "<REQUIRED:OFFICIAL_NSE_WEEKEND_CLOSURE_REFERENCE>",
        "holidays": [
            {
                "date": "<OPTIONAL:YYYY-MM-DD>",
                "source_ref": "<REQUIRED_IF_PRESENT:NSE_HOLIDAY_CIRCULAR_REF>",
            }
        ],
        "special_sessions": [
            {
                "date": "<OPTIONAL:YYYY-MM-DD>",
                "open_at": "<REQUIRED_IF_PRESENT:YYYY-MM-DDTHH:MM:SS+05:30>",
                "close_at": "<REQUIRED_IF_PRESENT:YYYY-MM-DDTHH:MM:SS+05:30>",
                "cutoff_at": None,
                "source_ref": "<REQUIRED_IF_PRESENT:NSE_SPECIAL_SESSION_CIRCULAR_REF>",
            }
        ],
        "amendments": [],
    }

    instrument_class_spec_template = {
        "schema_version": 1,
        "source": "<REQUIRED:AUTHORIZED_VENDOR_PRODUCT_NAME>",
        "source_ref": "<REQUIRED:DATED_DELIVERY_OR_LICENSE_REF>",
        "date_column": "<OPTIONAL_OR_NULL_IF_SUPPLYING_--observation-date>",
        "date_format": "%Y-%m-%d",
        "default_exchange": "NSE",
        "default_segment": "CM",
        "columns": {
            "isin": "<REQUIRED:VENDOR_ISIN_COLUMN>",
            "series": "<REQUIRED:VENDOR_SERIES_COLUMN>",
            "exchange_instrument_id": "<REQUIRED:VENDOR_EXCHANGE_INSTRUMENT_ID_COLUMN>",
            "instrument_class": "<REQUIRED:DOCUMENTED_CLASS_COLUMN_NOT_SERIES_OR_SCTYTPFLG>",
            "exchange": None,
            "segment": None,
        },
        "class_map": {
            "<VENDOR_ORDINARY_CODE>": "ordinary_share",
            "<VENDOR_ETF_CODE>": "etf",
            "<VENDOR_REIT_CODE>": "reit",
            "<VENDOR_INVIT_CODE>": "invit",
            "<VENDOR_DVR_CODE>": "dvr_share",
        },
    }

    checklist = {
        "schema_version": 1,
        "as_of": as_of_str,
        "mode": mode,
        "reference_plan": "docs/swing-source-qualification-plan.md",
        "template_guidance": (
            "Populate evidence_manifest.template.json via 'ieal swing capture' or verified "
            "receipts. Never invent publication or capture timestamps from retrieval time, "
            "file mtime, or observation date. All templates strictly conform to schema_version=1."
        ),
        "allowed_canonical_instrument_classes": sorted(CANONICAL_INSTRUMENT_CLASSES),
        "required_evidence_matrix": [
            {
                "need": "Calendar and phase",
                "gate": "ST-02",
                "current_status": calendar.get("status"),
                "documented_sessions_through_as_of": calendar.get(
                    "documented_sessions_through_as_of"
                ),
                "required_sessions": calendar.get("required_sessions"),
                "acceptance_evidence": "Dated source, amendment lineage and Asia/Kolkata timezone",
            },
            {
                "need": "MII/status",
                "kind": "mii",
                "gate": "ST-02",
                "current_status": st02_ev["mii"]["status"],
                "hash_matches_local_input": st02_ev["mii"]["hash_matches_local_input"],
                "acceptance_evidence": "Exact-date security master with timely version receipt",
            },
            {
                "need": "Instrument class",
                "kind": "instrument_class",
                "gate": "ST-02",
                "current_status": st02_ev["instrument_class"]["status"],
                "hash_matches_local_input": st02_ev["instrument_class"][
                    "hash_matches_local_input"
                ],
                "acceptance_evidence": (
                    "Exact-date documented ordinary-share classification and revision lineage"
                ),
            },
            {
                "need": "EOD prices",
                "kind": "bhavcopy",
                "gate": "ST-02",
                "current_status": st02_ev["bhavcopy"]["status"],
                "hash_matches_local_input": st02_ev["bhavcopy"]["hash_matches_local_input"],
                "acceptance_evidence": (
                    "Original CM payload, schema, release/capture receipt, and byte hash"
                ),
            },
            {
                "need": "Corporate actions",
                "kind": "corporate_actions",
                "gate": "ST-02",
                "current_status": st02_ev["corporate_actions"]["status"],
                "hash_matches_local_input": st02_ev["corporate_actions"][
                    "hash_matches_local_input"
                ],
                "acceptance_evidence": (
                    "Versioned split/bonus announcements with exact identity resolution"
                ),
            },
            {
                "need": "Opening restrictions",
                "kind": "opening_restrictions",
                "gate": "ST-04..06",
                "current_status": st04_ev["opening_restrictions"]["status"],
                "acceptance_evidence": (
                    "Open-effective phase permissions, halts, bands, lot and tick rules"
                ),
            },
            {
                "need": "Opening capacity",
                "kind": "opening_capacity",
                "gate": "ST-04..06",
                "current_status": st04_ev["opening_capacity"]["status"],
                "acceptance_evidence": (
                    "Same-session open/auction executable quantity or approved capacity product"
                ),
            },
            {
                "need": "Costs/settlement",
                "kind": "costs",
                "gate": "ST-04..06",
                "current_status": st04_ev["costs"]["status"],
                "acceptance_evidence": (
                    "Dated exchange, clearing, statutory fees, taxes, rounding and settlement lag"
                ),
            },
            {
                "need": "Benchmark",
                "kind": "benchmark",
                "gate": "ST-04..06",
                "current_status": st04_ev["benchmark"]["status"],
                "acceptance_evidence": (
                    "Licensed broad NSE cash-equity total-return series with valuation basis"
                ),
            },
        ],
        "vendor_qualification_questions": list(QUALIFICATION_QUESTIONS),
        "minimum_proof_package": [
            {
                "item": "Executed license/data-rights authority and intended-use record",
                "status": "external_approval_required",
            },
            {
                "item": "Delivery channel and endpoint documentation",
                "status": "external_supply_required",
            },
            {
                "item": "Schema/version specification",
                "status": "external_supply_required",
            },
            {
                "item": "Original sample payload plus byte hash",
                "status": (
                    "captured"
                    if report.get("capture_store")
                    and isinstance(report["capture_store"], dict)
                    and report["capture_store"].get("status") == "verified"
                    else "pending_capture"
                ),
            },
            {
                "item": "Publication or contemporaneous capture receipts",
                "status": (
                    "satisfied_for_st02"
                    if report["gates"]["st02_scan"]["ready"]  # type: ignore[index]
                    else "missing_or_incomplete"
                ),
            },
            {
                "item": "Exact session/calendar and special-session amendments",
                "status": str(calendar.get("status")),
            },
            {
                "item": "Sample exact identity/class/restriction/action versions",
                "status": (
                    "st02_ready_st04_pending"
                    if report["gates"]["st02_scan"]["ready"]  # type: ignore[index]
                    else "incomplete"
                ),
            },
            {
                "item": "Coverage and gap audit with denominators and row-level reasons",
                "status": "supported_by_audit_swing_evidence_and_readiness",
            },
            {
                "item": "Approved ST-D02 manifest mapping each payload to evidence kind and cutoff",
                "status": (
                    "satisfied_for_st02"
                    if report["gates"]["st02_scan"]["ready"]  # type: ignore[index]
                    else "pending"
                ),
            },
            {
                "item": "Security/retention owner and incident contact",
                "status": "human_governance_required",
            },
        ],
    }

    return {
        "source_qualification_checklist.json": checklist,
        "evidence_manifest.template.json": evidence_template,
        "calendar_notice_spec.template.json": calendar_spec_template,
        "instrument_class_import_spec.template.json": instrument_class_spec_template,
    }


def render_readiness_markdown(report: dict[str, object]) -> str:
    """Render a deterministic Markdown summary of readiness and blockers."""
    gates = report["gates"]
    assert isinstance(gates, dict)
    st02 = gates["st02_scan"]
    st04 = gates["st04_06_execution_eval"]
    st07 = gates["st07_paper_operation"]
    assert isinstance(st02, dict) and isinstance(st04, dict) and isinstance(st07, dict)
    usability = report["dataset_usability"]
    assert isinstance(usability, dict)

    lines = [
        "# Swing Real-Data Evidence Readiness",
        "",
        f"**As-of session:** `{report['as_of']}`",
        f"**Mode:** `{report['mode']}`",
        f"**ST-02 scan verdict:** `{st02['verdict']}`",
        "",
        "## Gate Summary",
        "",
        "| Gate | Ready | Verdict | Blockers |",
        "| --- | --- | --- | --- |",
        (
            f"| ST-02 Diagnostic Scan | `{str(st02['ready']).lower()}` | `{st02['verdict']}` | "
            f"{', '.join(st02['blockers']) or 'none'} |"
        ),
        (
            f"| ST-04..06 Execution & Eval | `{str(st04['ready']).lower()}` | `{st04['verdict']}` | "
            f"{', '.join(st04['blockers'])} |"
        ),
        (
            f"| ST-07 Supervised Paper | `{str(st07['ready']).lower()}` | `{st07['verdict']}` | "
            f"{', '.join(st07['blockers'])} |"
        ),
        "",
        "## Local Dataset Contribution Audit",
        "",
        "| Dataset | Offline Diagnostics | Real Scan | Blocking Reasons |",
        "| --- | --- | --- | --- |",
    ]
    for name, item in sorted(usability.items()):
        assert isinstance(item, dict)
        reasons = ", ".join(item.get("reasons_cannot_contribute") or []) or "none"
        lines.append(
            f"| `{name}` | `{str(item['can_contribute_to_offline_diagnostics']).lower()}` | "
            f"`{str(item['can_contribute_to_real_scan']).lower()}` | {reasons} |"
        )
    lines.extend([
        "",
        "## Remaining Functional and Human-Approval Dependencies",
        "",
        *(
            f"- {dep}"
            for dep in report["external_dependencies_requiring_license_or_approval"]  # type: ignore[union-attr]
        ),
        "",
        "## Generated Qualification Package",
        "",
        "- `qualification_package/source_qualification_checklist.json`",
        "- `qualification_package/evidence_manifest.template.json`",
        "- `qualification_package/calendar_notice_spec.template.json`",
        "- `qualification_package/instrument_class_import_spec.template.json`",
        "",
    ])
    return "\n".join(lines)


def write_swing_readiness_package(report: dict[str, object], output_dir: Path) -> Path:
    """Atomically publish a deterministic readiness bundle and qualification templates."""
    if output_dir.exists():
        raise FileExistsError(f"Output directory already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=output_dir.parent))
    try:
        qual_dir = staging / "qualification_package"
        qual_dir.mkdir()
        templates = build_qualification_templates(report)
        output_hashes: dict[str, str] = {}

        def _write(rel_path: str, payload: bytes) -> None:
            target = staging / rel_path
            target.write_bytes(payload)
            output_hashes[rel_path] = hashlib.sha256(payload).hexdigest()

        _write(
            "readiness_report.json",
            (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        _write(
            "readiness_report.md",
            render_readiness_markdown(report).encode("utf-8"),
        )
        for filename, content in sorted(templates.items()):
            _write(
                f"qualification_package/{filename}",
                (json.dumps(content, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            )
        manifest = {
            "schema_version": 1,
            "scope": "swing_evidence_readiness_bundle",
            "as_of": report["as_of"],
            "mode": report["mode"],
            "verdict": report["verdict"],
            "output_hashes": dict(sorted(output_hashes.items())),
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        staging.replace(output_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return output_dir / "readiness_report.md"
