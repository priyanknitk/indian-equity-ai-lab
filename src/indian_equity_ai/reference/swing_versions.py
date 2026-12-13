"""Audit the availability of exact, locally supplied evidence versions."""

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints, field_validator
from pydantic_core import PydanticCustomError

EvidenceKind = Literal[
    "mii", "bhavcopy", "instrument_class", "corporate_actions", "opening_restrictions",
    "opening_capacity", "costs", "benchmark",
]
AuditMode = Literal["historical", "prospective"]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at: AwareDatetime
    ref: Reference

    @field_validator("at", mode="before")
    @classmethod
    def explicit_offset(cls, value: object) -> datetime:
        if not isinstance(value, str):
            raise PydanticCustomError(
                "receipt_timestamp_type", "Receipt requires an ISO timestamp with a timezone offset"
            )
        return datetime.fromisoformat(value)


class EvidenceVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: EvidenceKind
    session: date
    source: Reference
    artifact: Path
    sha256: Digest
    supersedes: Digest | None = None
    publication: Receipt | None = None
    capture: Receipt | None = None

    def receipts(self, mode: AuditMode) -> list[Receipt]:
        candidates = (self.publication, self.capture) if mode == "historical" else (self.capture,)
        return [receipt for receipt in candidates if receipt is not None]


class EvidenceManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    versions: list[EvidenceVersion]


def evidence_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def load_evidence_versions(
    path: Path | None,
) -> tuple[str | None, dict[tuple[EvidenceKind, date], dict[str, EvidenceVersion]]]:
    if path is None:
        return None, {}
    payload = path.read_bytes()
    manifest = EvidenceManifest.model_validate_json(payload)
    groups: dict[tuple[EvidenceKind, date], dict[str, EvidenceVersion]] = {}
    artifact_hashes: dict[Path, str] = {}
    for version in manifest.versions:
        artifact = (path.parent / version.artifact).resolve()
        if artifact not in artifact_hashes:
            artifact_hashes[artifact] = evidence_sha256(artifact)
        if artifact_hashes[artifact] != version.sha256:
            raise ValueError(f"Evidence SHA-256 mismatch for {version.kind} on {version.session}")
        versions = groups.setdefault((version.kind, version.session), {})
        if version.sha256 in versions:
            raise ValueError(f"Duplicate evidence version: {version.kind} on {version.session}")
        versions[version.sha256] = version
    for versions in groups.values():
        for version in versions.values():
            _ancestors(version, versions)
    return hashlib.sha256(payload).hexdigest(), groups


def _ancestors(
    version: EvidenceVersion, versions: dict[str, EvidenceVersion]
) -> set[str]:
    seen = {version.sha256}
    parent = version.supersedes
    while parent is not None:
        if parent in seen:
            raise ValueError(f"Cyclic evidence revisions: {version.kind} on {version.session}")
        prior = versions.get(parent)
        if prior is None or prior.source != version.source:
            raise ValueError(f"Missing or cross-source revision: {version.kind} on {version.session}")
        seen.add(parent)
        parent = prior.supersedes
    return seen - {version.sha256}


def audit_versions(
    versions: dict[str, EvidenceVersion], cutoff: datetime | None, mode: AuditMode
) -> dict[str, object]:
    """Check supplied attestations, not the authority or content of the receipts."""
    timely: set[str] = set()
    rows = []
    for digest, version in sorted(versions.items()):
        receipts = version.receipts(mode)
        earliest = min((receipt.at for receipt in receipts), default=None)
        if earliest is None:
            state = "no_capture_receipt" if mode == "prospective" else "no_timing_receipt"
        elif cutoff is None:
            state = "cutoff_unset"
        elif earliest > cutoff:
            state = "late"
        else:
            state = "timely_attested"
            timely.add(digest)
        rows.append({
            "sha256": digest,
            "source": version.source,
            "supersedes": version.supersedes,
            "publication": version.publication.model_dump(mode="json")
            if version.publication else None,
            "capture": version.capture.model_dump(mode="json") if version.capture else None,
            "availability": state,
        })
    superseded = {
        ancestor for digest in timely for ancestor in _ancestors(versions[digest], versions)
    }
    selected = timely - superseded
    if not versions:
        status = "missing_version"
    elif cutoff is None:
        status = "cutoff_unset"
    elif not selected:
        status = "no_timely_version"
    else:
        status = "timely_attested" if len(selected) == 1 else "conflict"
    return {
        "cutoff_utc": cutoff.astimezone(UTC).isoformat() if cutoff is not None else None,
        "status": status,
        "selected_sha256": next(iter(selected)) if len(selected) == 1 else None,
        "versions": rows,
    }
