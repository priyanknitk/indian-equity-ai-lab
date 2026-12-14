"""Verify official NSE CM archives for explicitly labeled historical research."""

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlparse


class HistoricalArchiveError(RuntimeError):
    """Raised when a normalized partition cannot be bound to an official archive."""


@dataclass(frozen=True, slots=True)
class HistoricalBhavcopyArchive:
    source_file: str
    source_url: str
    source_archive_sha256: str
    target_sha256: str
    assumption: str = "historical_archive_assumption"


def verify_historical_bhavcopy_archive(
    data_dir: Path, trading_date: date
) -> HistoricalBhavcopyArchive:
    """Bind a normalized partition to its retained, official source archive."""
    partition = (
        data_dir
        / "provider=nse_cm_all_series"
        / "interval=1d"
        / f"year={trading_date.year}"
        / f"date={trading_date.isoformat()}.parquet"
    )
    manifest_path = partition.with_suffix(".manifest.json")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise HistoricalArchiveError(
            f"Missing Bhavcopy sidecar manifest for {trading_date}"
        ) from exc
    except ValueError as exc:
        raise HistoricalArchiveError(
            f"Invalid Bhavcopy sidecar manifest for {trading_date}: {exc}"
        ) from exc
    required = (
        "trading_date", "source_file", "source_url", "source_archive_sha256",
        "target_sha256",
    )
    missing = [field for field in required if not manifest.get(field)]
    if missing:
        raise HistoricalArchiveError(
            f"Bhavcopy sidecar missing fields for {trading_date}: {', '.join(missing)}"
        )
    if str(manifest["trading_date"]) != trading_date.isoformat():
        raise HistoricalArchiveError(f"Bhavcopy sidecar trading date mismatch for {trading_date}")
    source_url = str(manifest["source_url"])
    parsed = urlparse(source_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "nsearchives.nseindia.com"
        or not parsed.path.startswith("/content/cm/")
    ):
        raise HistoricalArchiveError(
            f"Bhavcopy source URL is not the official NSE CM archive: {source_url}"
        )
    source_file = Path(str(manifest["source_file"])).name
    archive = (
        data_dir.parent
        / "source"
        / "nse_cm_bhavcopy"
        / f"year={trading_date.year}"
        / f"month={trading_date.month:02d}"
        / f"day={trading_date.day:02d}"
        / source_file
    )
    if not archive.is_file():
        raise HistoricalArchiveError(f"Retained official Bhavcopy archive is missing: {archive}")
    with archive.open("rb") as handle:
        actual_source_sha = hashlib.file_digest(handle, "sha256").hexdigest()
    with partition.open("rb") as handle:
        actual_target_sha = hashlib.file_digest(handle, "sha256").hexdigest()
    if actual_source_sha != manifest["source_archive_sha256"]:
        raise HistoricalArchiveError(
            f"Official Bhavcopy archive SHA-256 mismatch for {trading_date}"
        )
    if actual_target_sha != manifest["target_sha256"]:
        raise HistoricalArchiveError(
            f"Normalized Bhavcopy target SHA-256 mismatch for {trading_date}"
        )
    return HistoricalBhavcopyArchive(
        source_file=source_file,
        source_url=source_url,
        source_archive_sha256=actual_source_sha,
        target_sha256=actual_target_sha,
    )
