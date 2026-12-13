"""Import official NSE CM MII security masters and dated symbol changes."""

import csv
import gzip
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TextIO

import polars as pl

from indian_equity_ai.reference.security_identity import (
    IdentityObservation,
    SecurityStatusObservation,
    SymbolTransition,
)

NSE_SECURITY_MASTER_SOURCE = "NSE CM MII Security File"
NSE_ALL_REPORTS_URL = "https://www.nseindia.com/all-reports"
NSE_SYMBOL_CHANGE_SOURCE = "NSE symbol change history"
NSE_SYMBOL_CHANGE_URL = (
    "https://nsearchives.nseindia.com/content/equities/symbolchange.csv"
)
PROVIDER_SOURCE_URLS = {
    "tejhq": "https://huggingface.co/datasets/tejhq/indian-markets",
    "nse_bhavcopy": "https://nsearchives.nseindia.com/content/cm/",
}


@dataclass(frozen=True, slots=True)
class SecurityMasterImportResult:
    identity_observations: list[IdentityObservation]
    status_observations: list[SecurityStatusObservation]
    skipped_rows: int
    duplicate_rows: int
    warnings: list[str]


@dataclass(frozen=True, slots=True)
class SymbolTransitionImportResult:
    transitions: list[SymbolTransition]
    skipped_rows: int
    duplicate_rows: int
    warnings: list[str]


def _open_csv(path: Path) -> TextIO:
    if path.suffix.casefold() == ".gz":
        return gzip.open(path, "rt", newline="", encoding="utf-8-sig")
    return path.open(newline="", encoding="utf-8-sig")


def _optional_text(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _optional_datetime(value: object) -> datetime | None:
    text = _optional_text(value)
    return datetime.fromisoformat(text) if text else None


def _master_date(value: object) -> date | None:
    text = _optional_text(value)
    if not text or text in {"0", "-", "NA", "N/A"}:
        return None
    if text.isdigit() and len(text) in {9, 10}:
        return datetime.fromtimestamp(int(text), UTC).date()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Unsupported NSE master date: {text!r}")


def read_nse_security_master_csv(
    path: Path,
    observation_date: date,
    retrieved_at: datetime | None = None,
    source_url: str = NSE_ALL_REPORTS_URL,
) -> SecurityMasterImportResult:
    """Read one dated NSE CM MII security-master export."""
    identity_observations: list[IdentityObservation] = []
    status_observations: list[SecurityStatusObservation] = []
    warnings: list[str] = []
    skipped = 0
    duplicates = 0
    seen: set[str] = set()
    retrieval_time = retrieved_at or datetime.now(UTC)

    with _open_csv(path) as handle:
        reader = csv.DictReader(handle)
        required = {
            "TckrSymb", "SctySrs", "ISIN", "FinInstrmId", "FinInstrmNm",
            "SctyStsNrmlMkt", "ElgbltyNrmlMkt", "DelFlg",
        }
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"NSE security master missing columns: {sorted(missing)}")

        for line_number, row in enumerate(reader, start=2):
            symbol = _optional_text(row["TckrSymb"]).upper()
            series = _optional_text(row["SctySrs"]).upper()
            if not symbol or not series:
                skipped += 1
                warnings.append(f"Line {line_number}: missing symbol or series")
                continue
            try:
                identity = IdentityObservation(
                    observation_date=observation_date,
                    exchange="NSE",
                    segment="CM",
                    symbol=symbol,
                    series=series,
                    isin=_optional_text(row["ISIN"]).upper() or None,
                    exchange_instrument_id=_optional_text(row["FinInstrmId"]) or None,
                    source=NSE_SECURITY_MASTER_SOURCE,
                    source_url=source_url,
                    retrieved_at=retrieval_time,
                )
                status = SecurityStatusObservation(
                    observation_date=observation_date,
                    exchange=identity.exchange,
                    segment=identity.segment,
                    symbol=identity.symbol,
                    series=identity.series,
                    isin=identity.isin,
                    exchange_instrument_id=identity.exchange_instrument_id,
                    instrument_name=_optional_text(row["FinInstrmNm"]),
                    listing_date=_master_date(row.get("ListgDt")),
                    removal_date=_master_date(row.get("RmvlDt")),
                    readmission_date=_master_date(row.get("RadmssnDt")),
                    normal_market_status=_optional_text(row["SctyStsNrmlMkt"]),
                    normal_market_eligibility=_optional_text(row["ElgbltyNrmlMkt"]),
                    deletion_flag=_optional_text(row["DelFlg"]).upper(),
                    security_type=_optional_text(row.get("SctyTp")),
                    source=NSE_SECURITY_MASTER_SOURCE,
                    source_url=source_url,
                    retrieved_at=retrieval_time,
                )
            except ValueError as exc:
                skipped += 1
                warnings.append(f"Line {line_number}: {exc}")
                continue
            if identity.observation_id in seen:
                duplicates += 1
                continue
            seen.add(identity.observation_id)
            identity_observations.append(identity)
            status_observations.append(status)

    return SecurityMasterImportResult(
        identity_observations, status_observations, skipped, duplicates, warnings
    )


def read_nse_symbol_transitions_csv(
    path: Path,
    retrieved_at: datetime | None = None,
    source_url: str = NSE_SYMBOL_CHANGE_URL,
) -> SymbolTransitionImportResult:
    """Read NSE's effective-dated symbol-change history."""
    transitions: list[SymbolTransition] = []
    warnings: list[str] = []
    skipped = 0
    duplicates = 0
    seen: set[tuple[date, str, str]] = set()
    retrieval_time = retrieved_at or datetime.now(UTC)

    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = {"OLD SYMBOL", "NEW SYMBOL", "EFFECTIVE DATE"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"NSE symbol-change CSV missing columns: {sorted(missing)}")
        for line_number, row in enumerate(reader, start=2):
            try:
                effective = datetime.strptime(
                    _optional_text(row["EFFECTIVE DATE"]), "%d-%b-%Y"
                ).date()
                transition = SymbolTransition(
                    effective_date=effective,
                    exchange="NSE",
                    segment="CM",
                    old_symbol=_optional_text(row["OLD SYMBOL"]),
                    new_symbol=_optional_text(row["NEW SYMBOL"]),
                    source=NSE_SYMBOL_CHANGE_SOURCE,
                    source_url=source_url,
                    retrieved_at=retrieval_time,
                )
            except ValueError as exc:
                skipped += 1
                warnings.append(f"Line {line_number}: {exc}")
                continue
            key = (transition.effective_date, transition.old_symbol, transition.new_symbol)
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            transitions.append(transition)

    return SymbolTransitionImportResult(
        transitions, skipped, duplicates, warnings
    )


def build_market_identity_observations(
    data_dir: Path,
    provider: str,
    retrieved_at: datetime | None = None,
) -> tuple[list[IdentityObservation], int]:
    """Extract exact-date identity observations from enriched local market files."""
    pattern = data_dir / f"provider={provider}" / "interval=1d" / "symbol=*.parquet"
    files = sorted(pattern.parent.glob(pattern.name))
    if not files:
        raise FileNotFoundError(f"No Parquet datasets found for provider={provider}")

    observations: list[IdentityObservation] = []
    skipped_rows = 0
    seen: set[str] = set()
    for path in files:
        frame = pl.read_parquet(path)
        if not {"date", "symbol", "series", "isin"}.issubset(frame.columns):
            skipped_rows += frame.height
            continue
        source = provider
        source_url = PROVIDER_SOURCE_URLS.get(provider, "")
        manifest_path = path.with_suffix(".manifest.json")
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            retrieved = _optional_datetime(manifest.get("retrieved_at_utc"))
        else:
            retrieved = retrieved_at
        for row in frame.select(
            "date", "symbol", "series", "isin",
            pl.col("exchange_instrument_id")
            if "exchange_instrument_id" in frame.columns
            else pl.lit(None, dtype=pl.String).alias("exchange_instrument_id"),
        ).iter_rows(named=True):
            series = _optional_text(row["series"])
            if not series:
                skipped_rows += 1
                continue
            observation = IdentityObservation(
                observation_date=row["date"],
                exchange="NSE",
                segment="CM",
                symbol=row["symbol"],
                series=series,
                isin=row["isin"],
                exchange_instrument_id=row["exchange_instrument_id"],
                source=source,
                source_url=source_url,
                retrieved_at=retrieved,
            )
            if observation.observation_id not in seen:
                seen.add(observation.observation_id)
                observations.append(observation)
    return observations, skipped_rows
