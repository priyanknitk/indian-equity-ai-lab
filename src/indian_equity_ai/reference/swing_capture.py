"""Append-only prospective capture manifest and tamper-evident receipt store.

All input files must be locally supplied, already-authorized evidence artifacts.
This module performs no network requests, never infers timestamps from file
modification times or dates, and never invents publication proofs.
"""

import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from indian_equity_ai.reference.swing_calendar import SESSION_KINDS, read_swing_calendar
from indian_equity_ai.reference.swing_versions import (
    AuditMode,
    Digest,
    EvidenceKind,
    EvidenceManifest,
    EvidenceVersion,
    Receipt,
    Reference,
    audit_versions,
    evidence_sha256,
    load_evidence_versions,
)

RECEIPTS_FILENAME = "receipts.jsonl"
MANIFEST_FILENAME = "manifest.json"
ARTIFACTS_DIRNAME = "artifacts"
LOCK_DIRNAME = ".capture.lock"
OPENING_EVIDENCE_KINDS: frozenset[EvidenceKind] = frozenset({
    "opening_restrictions",
    "opening_capacity",
})
SAFE_SUFFIX_RE = re.compile(r"^(?:\.[A-Za-z0-9]{1,12}){0,2}$")


class CaptureError(RuntimeError):
    """Raised when an append-only capture operation or verification fails closed."""


class CaptureReceiptRecord(BaseModel):
    """One immutable, hash-chained entry in the append-only capture receipt log."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    sequence: Annotated[int, Field(ge=1)]
    receipt_id: Reference
    previous_receipt_hash: Digest | None
    receipt_hash: Digest
    kind: EvidenceKind
    session: date
    source: Reference
    artifact: Reference
    original_filename: Reference
    size_bytes: Annotated[int, Field(gt=0)]
    sha256: Digest
    supersedes: Digest | None = None
    capture: Receipt
    publication: Receipt | None = None
    schema_version_ref: Reference | None = None
    license_ref: Reference | None = None

    def to_evidence_version(self) -> EvidenceVersion:
        return EvidenceVersion(
            kind=self.kind,
            session=self.session,
            source=self.source,
            artifact=Path(self.artifact),
            sha256=self.sha256,
            supersedes=self.supersedes,
            publication=self.publication,
            capture=self.capture,
        )


@dataclass(frozen=True, slots=True)
class CaptureStoreSummary:
    capture_dir: Path
    receipt_count: int
    head_receipt_hash: str | None
    manifest_sha256: str | None
    sessions: tuple[str, ...]
    counts_by_kind: dict[str, int]
    counts_by_session: dict[str, int]
    records: tuple[CaptureReceiptRecord, ...]


@dataclass(frozen=True, slots=True)
class CaptureResult:
    record: CaptureReceiptRecord
    artifact_path: Path
    manifest_path: Path
    manifest_sha256: str
    timeliness_status: str | None


def parse_aware_timestamp(value: str | datetime, field: str) -> datetime:
    """Parse and require an explicit timezone-aware ISO-8601 timestamp."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise CaptureError(
                f"{field} must be an ISO-8601 timestamp with an explicit timezone offset: {exc}"
            ) from exc
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise CaptureError(f"{field} must be a timezone-aware ISO-8601 timestamp")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise CaptureError(f"{field} requires an explicit timezone offset")
    return parsed


def _compute_receipt_hash(payload: dict[str, object]) -> str:
    material = {key: value for key, value in payload.items() if key != "receipt_hash"}
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _safe_suffix(path: Path) -> str:
    name = path.name
    if name.casefold().endswith(".csv.gz"):
        suffix = name[-7:].lower()
    elif name.casefold().endswith(".json.gz"):
        suffix = name[-8:].lower()
    else:
        suffix = path.suffix.lower()
    if not SAFE_SUFFIX_RE.fullmatch(suffix):
        return ""
    return suffix


def _verified_artifact_path(capture_dir: Path, relative_artifact: str) -> Path:
    root = capture_dir.resolve()
    candidate = (root / relative_artifact).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise CaptureError(
            f"Captured artifact path escapes capture directory: {relative_artifact}"
        ) from exc
    return candidate


def _manifest_bytes(records: list[CaptureReceiptRecord]) -> bytes:
    manifest = EvidenceManifest(
        schema_version=1,
        versions=[record.to_evidence_version() for record in records],
    )
    payload = manifest.model_dump(mode="json")
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _load_and_verify_records(capture_dir: Path) -> list[CaptureReceiptRecord]:
    receipts_path = capture_dir / RECEIPTS_FILENAME
    manifest_path = capture_dir / MANIFEST_FILENAME
    if not receipts_path.exists():
        if manifest_path.exists():
            raise CaptureError(
                f"Manifest exists without append-only receipt log: {receipts_path}"
            )
        return []

    raw_lines = receipts_path.read_text(encoding="utf-8").splitlines()
    records: list[CaptureReceiptRecord] = []
    seen_versions: dict[tuple[EvidenceKind, date], dict[str, CaptureReceiptRecord]] = {}
    prior_hash: str | None = None

    for index, line in enumerate(raw_lines, start=1):
        if not line.strip():
            raise CaptureError(f"Blank line in receipt log at line {index}")
        try:
            record = CaptureReceiptRecord.model_validate_json(line)
        except ValidationError as exc:
            raise CaptureError(f"Invalid capture receipt at line {index}: {exc}") from exc
        if record.sequence != index:
            raise CaptureError(
                f"Non-contiguous capture sequence at line {index}: got {record.sequence}"
            )
        if record.previous_receipt_hash != prior_hash:
            raise CaptureError(
                f"Broken capture receipt hash chain at sequence {record.sequence}"
            )
        expected_hash = _compute_receipt_hash(record.model_dump(mode="json"))
        if record.receipt_hash != expected_hash:
            raise CaptureError(
                f"Tampered capture receipt hash at sequence {record.sequence}"
            )
        artifact_path = _verified_artifact_path(capture_dir, record.artifact)
        if not artifact_path.is_file():
            raise CaptureError(
                f"Missing captured artifact for sequence {record.sequence}: {record.artifact}"
            )
        actual_size = artifact_path.stat().st_size
        if actual_size != record.size_bytes:
            raise CaptureError(
                f"Captured artifact size mismatch at sequence {record.sequence}: "
                f"expected {record.size_bytes}, found {actual_size}"
            )
        actual_sha = evidence_sha256(artifact_path)
        if actual_sha != record.sha256:
            raise CaptureError(
                f"Captured artifact SHA-256 mismatch at sequence {record.sequence}: "
                f"{record.artifact}"
            )
        group = seen_versions.setdefault((record.kind, record.session), {})
        if record.sha256 in group:
            raise CaptureError(
                f"Duplicate captured version in log: {record.kind} on {record.session}"
            )
        if record.supersedes is not None:
            parent = group.get(record.supersedes)
            if parent is None or parent.source != record.source:
                raise CaptureError(
                    f"Missing or cross-source supersedes at sequence {record.sequence}: "
                    f"{record.kind} on {record.session}"
                )
        group[record.sha256] = record
        prior_hash = record.receipt_hash
        records.append(record)

    if records:
        if not manifest_path.is_file():
            raise CaptureError(f"Missing materialized evidence manifest: {manifest_path}")
        try:
            _, manifest_groups = load_evidence_versions(manifest_path)
        except (OSError, ValueError) as exc:
            raise CaptureError(f"Materialized manifest validation failed: {exc}") from exc
        manifest_count = sum(len(items) for items in manifest_groups.values())
        if manifest_count != len(records):
            raise CaptureError(
                f"Manifest version count ({manifest_count}) does not match "
                f"receipt log ({len(records)})"
            )
        for record in records:
            expected_version = record.to_evidence_version()
            actual_version = manifest_groups.get((record.kind, record.session), {}).get(
                record.sha256
            )
            if actual_version != expected_version:
                raise CaptureError(
                    f"Manifest drift detected for {record.kind} on {record.session} "
                    f"({record.sha256[:12]})"
                )
    return records


def verify_capture_store(capture_dir: Path) -> CaptureStoreSummary:
    """Verify the entire append-only receipt chain, artifact bytes, and manifest."""
    if not capture_dir.is_dir():
        raise CaptureError(f"Capture directory not found: {capture_dir}")
    records = _load_and_verify_records(capture_dir)
    if not records:
        raise CaptureError(f"Capture directory contains no recorded receipts: {capture_dir}")
    manifest_path = capture_dir / MANIFEST_FILENAME
    counts_by_kind = Counter(record.kind for record in records)
    counts_by_session = Counter(record.session.isoformat() for record in records)
    return CaptureStoreSummary(
        capture_dir=capture_dir,
        receipt_count=len(records),
        head_receipt_hash=records[-1].receipt_hash,
        manifest_sha256=evidence_sha256(manifest_path),
        sessions=tuple(sorted(counts_by_session)),
        counts_by_kind=dict(sorted(counts_by_kind.items())),
        counts_by_session=dict(sorted(counts_by_session.items())),
        records=tuple(records),
    )


def _timeliness_against_calendar(
    calendar_file: Path,
    kind: EvidenceKind,
    session: date,
    captured_at: datetime,
) -> str:
    calendar = read_swing_calendar(calendar_file)
    entry = calendar.get(session)
    if entry is None:
        return "session_not_in_calendar"
    if entry.kind not in SESSION_KINDS:
        return "session_closed"
    bound = entry.open_at if kind in OPENING_EVIDENCE_KINDS else entry.cutoff_at
    if bound is None:
        return "cutoff_unset"
    return "timely_attested" if captured_at.astimezone(UTC) <= bound.astimezone(UTC) else "late"


def _copy_artifact_immutably(input_path: Path, destination: Path, expected_sha256: str) -> int:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if not destination.is_file():
            raise CaptureError(f"Artifact destination is not a file: {destination}")
        if evidence_sha256(destination) != expected_sha256:
            raise CaptureError(
                f"Existing content-addressed artifact is corrupt: {destination}"
            )
        return destination.stat().st_size

    staging = destination.parent / f".{destination.name}.tmp-{os.getpid()}"
    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with input_path.open("rb") as src, staging.open("wb") as dst:
            while chunk := src.read(1024 * 1024):
                dst.write(chunk)
                hasher.update(chunk)
                total_bytes += len(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        if hasher.hexdigest() != expected_sha256:
            raise CaptureError(
                f"Input file changed while copying into capture store: {input_path}"
            )
        os.replace(staging, destination)
    except BaseException:
        if staging.exists():
            staging.unlink(missing_ok=True)
        raise
    return total_bytes


def capture_evidence_artifact(
    capture_dir: Path,
    input_path: Path,
    *,
    kind: EvidenceKind,
    session: date,
    source: str,
    captured_at: datetime,
    capture_ref: str | None = None,
    publication_at: datetime | None = None,
    publication_ref: str | None = None,
    supersedes: str | None = None,
    schema_version_ref: str | None = None,
    license_ref: str | None = None,
    calendar_file: Path | None = None,
) -> CaptureResult:
    """Append one locally supplied authorized artifact and materialize manifest.json."""
    if not input_path.is_file():
        raise CaptureError(f"Input evidence file not found: {input_path}")
    input_size = input_path.stat().st_size
    if input_size <= 0:
        raise CaptureError(f"Cannot capture an empty 0-byte artifact: {input_path}")

    source_clean = source.strip()
    if not source_clean:
        raise CaptureError("source must be a non-empty string")
    capture_instant = parse_aware_timestamp(captured_at, "captured_at")

    if (publication_at is None) != (publication_ref is None):
        raise CaptureError(
            "publication_at and publication_ref must either both be supplied or both be omitted"
        )
    publication_receipt: Receipt | None = None
    if publication_at is not None and publication_ref is not None:
        pub_instant = parse_aware_timestamp(publication_at, "publication_at")
        pub_ref_clean = publication_ref.strip()
        if not pub_ref_clean:
            raise CaptureError("publication_ref must be non-empty when publication_at is supplied")
        publication_receipt = Receipt(at=pub_instant.isoformat(), ref=pub_ref_clean)

    timeliness: str | None = None
    if calendar_file is not None:
        try:
            timeliness = _timeliness_against_calendar(
                calendar_file, kind, session, capture_instant
            )
        except (OSError, ValueError) as exc:
            raise CaptureError(f"Calendar validation failed: {exc}") from exc

    digest = evidence_sha256(input_path)
    capture_dir.mkdir(parents=True, exist_ok=True)
    lock_dir = capture_dir / LOCK_DIRNAME
    try:
        lock_dir.mkdir()
    except FileExistsError as exc:
        raise CaptureError(
            f"Another capture writer is active or a stale lock remains: {lock_dir}"
        ) from exc

    try:
        existing = _load_and_verify_records(capture_dir)
        group = {
            record.sha256: record
            for record in existing
            if record.kind == kind and record.session == session
        }
        if digest in group:
            raise CaptureError(
                f"Evidence version already captured for {kind} on {session}: {digest}"
            )
        if supersedes is not None:
            parent = group.get(supersedes)
            if parent is None or parent.source != source_clean:
                raise CaptureError(
                    f"Cannot supersede unknown or cross-source version {supersedes} "
                    f"for {kind} on {session}"
                )

        sequence = len(existing) + 1
        previous_hash = existing[-1].receipt_hash if existing else None
        resolved_capture_ref = (
            capture_ref.strip()
            if capture_ref is not None and capture_ref.strip()
            else f"local-capture-log:seq-{sequence:06d}:{digest[:16]}"
        )
        if capture_ref is not None and not capture_ref.strip():
            raise CaptureError("capture_ref cannot be blank when provided")
        capture_receipt = Receipt(at=capture_instant.isoformat(), ref=resolved_capture_ref)

        suffix = _safe_suffix(input_path)
        relative_artifact = (
            Path(ARTIFACTS_DIRNAME) / kind / session.isoformat() / f"{digest}{suffix}"
        ).as_posix()
        destination = _verified_artifact_path(capture_dir, relative_artifact)
        copied_size = _copy_artifact_immutably(input_path, destination, digest)

        receipt_id = f"capture-{sequence:06d}-{digest[:12]}"
        base_payload: dict[str, object] = {
            "schema_version": 1,
            "sequence": sequence,
            "receipt_id": receipt_id,
            "previous_receipt_hash": previous_hash,
            "kind": kind,
            "session": session.isoformat(),
            "source": source_clean,
            "artifact": relative_artifact,
            "original_filename": input_path.name,
            "size_bytes": copied_size,
            "sha256": digest,
            "supersedes": supersedes,
            "capture": capture_receipt.model_dump(mode="json"),
            "publication": (
                publication_receipt.model_dump(mode="json")
                if publication_receipt is not None
                else None
            ),
            "schema_version_ref": (
                schema_version_ref.strip()
                if schema_version_ref is not None and schema_version_ref.strip()
                else None
            ),
            "license_ref": (
                license_ref.strip()
                if license_ref is not None and license_ref.strip()
                else None
            ),
        }
        receipt_hash = _compute_receipt_hash(base_payload)
        record = CaptureReceiptRecord.model_validate({
            **base_payload,
            "receipt_hash": receipt_hash,
        })

        all_records = [*existing, record]
        manifest_payload = _manifest_bytes(all_records)
        manifest_path = capture_dir / MANIFEST_FILENAME
        manifest_staging = capture_dir / f".{MANIFEST_FILENAME}.tmp-{os.getpid()}"
        receipts_path = capture_dir / RECEIPTS_FILENAME

        # Append one JSON line to receipts.jsonl and atomically replace manifest.json.
        line_bytes = (
            json.dumps(record.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
            + "\n"
        ).encode("utf-8")
        with receipts_path.open("ab") as handle:
            handle.write(line_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            with manifest_staging.open("wb") as handle:
                handle.write(manifest_payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(manifest_staging, manifest_path)
        except BaseException:
            if manifest_staging.exists():
                manifest_staging.unlink(missing_ok=True)
            raise

        # Self-verify materialized manifest with swing_versions loader.
        manifest_sha, _ = load_evidence_versions(manifest_path)
        assert manifest_sha is not None
        return CaptureResult(
            record=record,
            artifact_path=destination,
            manifest_path=manifest_path,
            manifest_sha256=manifest_sha,
            timeliness_status=timeliness,
        )
    finally:
        try:
            lock_dir.rmdir()
        except OSError:
            pass


def resolve_timely_artifact(
    capture_dir: Path,
    kind: EvidenceKind,
    session: date,
    cutoff: datetime,
    mode: AuditMode,
) -> Path:
    """Resolve the uniquely timely captured artifact path after verifying the store."""
    verify_capture_store(capture_dir)
    manifest_path = capture_dir / MANIFEST_FILENAME
    _, groups = load_evidence_versions(manifest_path)
    versions = groups.get((kind, session), {})
    audit = audit_versions(versions, cutoff, mode)
    if audit["status"] != "timely_attested" or audit["selected_sha256"] is None:
        raise CaptureError(
            f"No uniquely timely {kind} evidence in {capture_dir} for {session}: {audit['status']}"
        )
    selected = versions[str(audit["selected_sha256"])]
    return _verified_artifact_path(capture_dir, selected.artifact.as_posix())
