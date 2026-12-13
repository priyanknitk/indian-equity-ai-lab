"""Official NSE CM Bhavcopy ingestion across legacy and UDiFF schema generations."""

import csv
import gzip
import hashlib
import json
import os
import shutil
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from pathlib import Path

import httpx
import polars as pl

from indian_equity_ai.ingestion.nse_calendar import is_nse_session_candidate

PARSER_VERSION = "2"
PROVIDER = "nse_cm_all_series"
LEGACY_CUTOVER = date(2024, 7, 8)
LEGACY_URL = (
    "https://nsearchives.nseindia.com/content/historical/EQUITIES/"
    "{year}/{month}/cm{stamp}bhav.csv.zip"
)
UDIFF_URL = (
    "https://nsearchives.nseindia.com/content/cm/"
    "BhavCopy_NSE_CM_0_0_0_{date}_F_0000.csv.zip"
)
NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}

NORMALIZED_FIELDS = [
    "date",
    "business_date",
    "exchange",
    "segment",
    "symbol",
    "series",
    "isin",
    "exchange_instrument_id",
    "instrument_type",
    "instrument_name",
    "session_id",
    "open",
    "high",
    "low",
    "close",
    "last",
    "previous_close",
    "settlement_price",
    "volume",
    "turnover",
    "trades",
    "market_lot",
    "source_generation",
    "source_file",
    "source_archive_sha256",
    "source_row_number",
    "source_row_sha256",
    "retrieved_at_utc",
    "parser_version",
    "validation_status",
    "validation_warnings",
]


class NseCmArchiveError(RuntimeError):
    """Raised when an NSE CM archive or its provenance is unusable."""


class NseCmFileNotFound(FileNotFoundError):
    """Raised when NSE has no archive for a requested date."""


@dataclass(frozen=True, slots=True)
class NseCmArchive:
    path: Path
    trading_date: date
    source_generation: str
    source_url: str
    sha256: str
    retrieved_at_utc: str


@dataclass(frozen=True, slots=True)
class NseCmIngestResult:
    trading_date: date
    status: str
    archive_path: Path | None
    output_path: Path | None
    source_generation: str | None
    raw_rows: int
    output_rows: int
    duplicate_rows: int
    conflict_rows: int
    warning_rows: int
    warnings: list[str]


@dataclass(frozen=True, slots=True)
class NseCmRangeResult:
    results: list[NseCmIngestResult]
    requested_start: date
    requested_end: date


def nse_cm_source_for_date(trading_date: date) -> tuple[str, str]:
    """Return the canonical source generation and URL for a trading date."""
    if trading_date >= LEGACY_CUTOVER:
        return (
            "udiff_v1",
            UDIFF_URL.format(date=trading_date.strftime("%Y%m%d")),
        )
    month = trading_date.strftime("%b").upper()
    return (
        "legacy_auto",
        LEGACY_URL.format(
            year=trading_date.year,
            month=month,
            stamp=trading_date.strftime("%d%b%Y").upper(),
        ),
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(content)
    os.replace(temporary, path)


def _archive_dir(root: Path, trading_date: date) -> Path:
    return (
        root
        / f"year={trading_date.year}"
        / f"month={trading_date.month:02d}"
        / f"day={trading_date.day:02d}"
    )


def _archive_manifest_path(archive_path: Path) -> Path:
    return archive_path.with_suffix(archive_path.suffix + ".manifest.json")


def _write_archive_manifest(
    archive: NseCmArchive, parse_summary: dict[str, object] | None = None
) -> Path:
    path = _archive_manifest_path(archive.path)
    manifest = {
        "schema_version": 1,
        "provider": PROVIDER,
        "trading_date": archive.trading_date.isoformat(),
        "source_generation": archive.source_generation,
        "source_url": archive.source_url,
        "source_file": archive.path.name,
        "source_file_size": archive.path.stat().st_size,
        "source_archive_sha256": archive.sha256,
        "retrieved_at_utc": archive.retrieved_at_utc,
    }
    if parse_summary:
        manifest.update({
            "detected_source_generation": parse_summary["source_generation"],
            "schema_fingerprint": parse_summary["schema_fingerprint"],
            "source_columns": parse_summary["source_columns"],
            "raw_rows": parse_summary["raw_rows"],
            "parser_version": PARSER_VERSION,
        })
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    os.replace(temporary, path)
    return path


def download_nse_cm_archive(
    trading_date: date,
    archive_root: Path,
    schema: str = "auto",
    timeout: float = 60.0,
    refresh: bool = False,
) -> NseCmArchive:
    """Download one official NSE CM archive, retaining immutable bytes."""
    source_generation, source_url = nse_cm_source_for_date(trading_date)
    if schema != "auto":
        if schema == "udiff-v1":
            source_generation = "udiff_v1"
            source_url = UDIFF_URL.format(date=trading_date.strftime("%Y%m%d"))
        elif schema in {"legacy-v1", "legacy-v2", "legacy-auto"}:
            source_generation = schema.replace("-", "_")
            month = trading_date.strftime("%b").upper()
            source_url = LEGACY_URL.format(
                year=trading_date.year,
                month=month,
                stamp=trading_date.strftime("%d%b%Y").upper(),
            )
        else:
            raise NseCmArchiveError(f"Unsupported schema: {schema}")

    target = _archive_dir(archive_root, trading_date) / source_url.rsplit("/", 1)[-1]
    if target.exists() and not refresh:
        digest = _sha256(target)
        manifest_path = _archive_manifest_path(target)
        retrieved_at = datetime.now(UTC).isoformat()
        if manifest_path.exists():
            prior = json.loads(manifest_path.read_text(encoding="utf-8"))
            if prior.get("source_archive_sha256") != digest:
                raise NseCmArchiveError(
                    f"Archive manifest SHA-256 mismatch for {target}"
                )
            retrieved_at = prior.get("retrieved_at_utc", retrieved_at)
        archive = NseCmArchive(
            target,
            trading_date,
            source_generation,
            source_url,
            digest,
            retrieved_at,
        )
        if not manifest_path.exists():
            _write_archive_manifest(archive)
        return archive

    with httpx.Client(
        headers=NSE_HEADERS, follow_redirects=True, timeout=timeout
    ) as client:
        response = client.get(source_url)
    if response.status_code == 404:
        raise NseCmFileNotFound(
            f"No NSE CM Bhavcopy found for {trading_date} in {source_generation}"
        )
    response.raise_for_status()

    content = response.content
    incoming_sha = hashlib.sha256(content).hexdigest()
    if target.exists() and _sha256(target) != incoming_sha:
        raise NseCmArchiveError(
            f"NSE republished {target.name} with a different SHA-256; "
            "the immutable existing archive was not overwritten"
        )
    _atomic_write(target, content)
    archive = NseCmArchive(
        target,
        trading_date,
        source_generation,
        source_url,
        incoming_sha,
        datetime.now(UTC).isoformat(),
    )
    try:
        _read_archive_rows(target)
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise NseCmArchiveError(f"Invalid archive returned by NSE: {target}") from exc
    _write_archive_manifest(archive)
    return archive


def retain_local_nse_cm_archive(
    input_path: Path,
    trading_date: date,
    archive_root: Path,
    schema: str = "auto",
    source_url: str = "",
) -> NseCmArchive:
    """Copy a user-provided NSE archive into the immutable archive store."""
    if not input_path.is_file():
        raise NseCmArchiveError(f"Input archive not found: {input_path}")
    source_generation, _ = nse_cm_source_for_date(trading_date)
    if schema != "auto":
        source_generation = schema.replace("-", "_")
    target = _archive_dir(archive_root, trading_date) / input_path.name
    incoming_sha = _sha256(input_path)
    if target.exists():
        existing_sha = _sha256(target)
        if existing_sha != incoming_sha:
            raise NseCmArchiveError(
                f"Archive already exists with a different SHA-256: {target}"
            )
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(input_path, target)
    archive = NseCmArchive(
        target,
        trading_date,
        source_generation,
        source_url or input_path.resolve().as_uri(),
        incoming_sha,
        datetime.now(UTC).isoformat(),
    )
    _read_archive_rows(target)
    manifest_path = _archive_manifest_path(target)
    if manifest_path.exists():
        prior = json.loads(manifest_path.read_text(encoding="utf-8"))
        if prior.get("source_archive_sha256") != incoming_sha:
            raise NseCmArchiveError(f"Archive manifest SHA-256 mismatch for {target}")
    else:
        _write_archive_manifest(archive)
    return archive


def _read_archive_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    if path.suffix.casefold() == ".zip":
        with zipfile.ZipFile(path) as archive:
            members = [name for name in archive.namelist() if name.lower().endswith(".csv")]
            if len(members) != 1:
                raise NseCmArchiveError(
                    f"{path} must contain exactly one CSV; found {members}"
                )
            text = archive.read(members[0]).decode("utf-8-sig")
    elif path.name.lower().endswith(".csv.gz") or path.suffix.casefold() == ".gz":
        with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as handle:
            text = handle.read()
    elif path.suffix.casefold() == ".csv":
        text = path.read_text(encoding="utf-8-sig")
    else:
        raise NseCmArchiveError(f"Unsupported archive type: {path}")
    reader = csv.DictReader(StringIO(text))
    if not reader.fieldnames:
        raise NseCmArchiveError(f"{path} has no CSV header")
    columns = [name.strip() if name else "" for name in reader.fieldnames]
    rows = [
        {(key or "").strip(): value for key, value in row.items()}
        for row in reader
    ]
    return columns, rows


def detect_nse_cm_generation(columns: list[str]) -> str:
    """Detect a schema generation from the actual CSV headers."""
    names = {column.strip() for column in columns if column.strip()}
    udiff_required = {
        "TradDt", "TckrSymb", "SctySrs", "OpnPric", "HghPric", "LwPric",
        "ClsPric", "TtlTradgVol",
    }
    if udiff_required <= names:
        return "udiff_v1"
    legacy_required = {
        "SYMBOL", "SERIES", "OPEN", "HIGH", "LOW", "CLOSE",
        "TOTTRDQTY", "TIMESTAMP",
    }
    if legacy_required <= names:
        return "legacy_v2" if {"ISIN", "TOTALTRADES"} & names else "legacy_v1"
    raise NseCmArchiveError(
        f"Unrecognized NSE CM Bhavcopy schema: {sorted(names)}"
    )


def _date_value(value: str, formats: tuple[str, ...]) -> date | None:
    text = value.strip()
    if not text:
        return None
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _float_value(value: str) -> tuple[float | None, bool]:
    text = value.strip().replace(",", "")
    if not text:
        return None, False
    try:
        return float(text), True
    except ValueError:
        return None, False


def _optional_float_value(value: str) -> tuple[float | None, bool]:
    if not value.strip():
        return None, True
    return _float_value(value)


def _int_value(value: str) -> tuple[int | None, bool]:
    text = value.strip().replace(",", "")
    if not text:
        return None, False
    try:
        return int(float(text)), True
    except ValueError:
        return None, False


def _row_warning(
    warnings: list[str], field: str, parsed: tuple[object, bool]
) -> object:
    value, valid = parsed
    if not valid:
        warnings.append(f"invalid {field}")
    return value


def _common_legacy_row(
    row: dict[str, str],
    source_row_number: int,
    source_row_sha256: str,
    archive: NseCmArchive,
) -> dict[str, object]:
    del source_row_number, source_row_sha256
    trading_date = _date_value(
        row.get("TIMESTAMP", ""),
        ("%d-%b-%Y", "%d-%B-%Y", "%d-%b-%y", "%d-%B-%y", "%Y-%m-%d"),
    )
    warnings: list[str] = []
    values = {
        "date": trading_date,
        "business_date": None,
        "exchange": "NSE",
        "segment": "CM",
        "symbol": (row.get("SYMBOL") or "").strip().upper(),
        "series": (row.get("SERIES") or "").strip().upper(),
        "isin": (row.get("ISIN") or "").strip().upper() or None,
        "exchange_instrument_id": None,
        "instrument_type": None,
        "instrument_name": None,
        "session_id": None,
    }
    for source_field, target_field in {
        "OPEN": "open",
        "HIGH": "high",
        "LOW": "low",
        "CLOSE": "close",
        "PREVCLOSE": "previous_close",
    }.items():
        values[target_field] = _row_warning(
            warnings, target_field, _float_value(row.get(source_field, ""))
        )
    values["last"] = _row_warning(
        warnings, "last", _optional_float_value(row.get("LAST", ""))
    )
    values["settlement_price"] = None
    values["volume"] = _row_warning(
        warnings, "volume", _int_value(row.get("TOTTRDQTY", ""))
    )
    values["turnover"] = _row_warning(
        warnings, "turnover", _float_value(row.get("TOTTRDVAL", ""))
    )
    values["trades"] = _row_warning(
        warnings, "trades", _int_value(row.get("TOTALTRADES", ""))
    ) if "TOTALTRADES" in row else None
    values["market_lot"] = None
    values["source_generation"] = archive.source_generation
    values["source_file"] = archive.path.name
    values["source_archive_sha256"] = archive.sha256
    values["retrieved_at_utc"] = archive.retrieved_at_utc
    values["parser_version"] = PARSER_VERSION
    return _validate_row(values, warnings)


def _common_udiff_row(
    row: dict[str, str],
    source_row_number: int,
    source_row_sha256: str,
    archive: NseCmArchive,
) -> dict[str, object]:
    del source_row_number, source_row_sha256
    warnings: list[str] = []
    values = {
        "date": _date_value(row.get("TradDt", ""), ("%Y-%m-%d",)),
        "business_date": _date_value(row.get("BizDt", ""), ("%Y-%m-%d",)),
        "exchange": (row.get("Src") or "NSE").strip().upper(),
        "segment": (row.get("Sgmt") or "CM").strip().upper(),
        "symbol": (row.get("TckrSymb") or "").strip().upper(),
        "series": (row.get("SctySrs") or "").strip().upper(),
        "isin": (row.get("ISIN") or "").strip().upper() or None,
        "exchange_instrument_id": (row.get("FinInstrmId") or "").strip() or None,
        "instrument_type": (row.get("FinInstrmTp") or "").strip().upper() or None,
        "instrument_name": (row.get("FinInstrmNm") or "").strip() or None,
        "session_id": (row.get("SsnId") or "").strip().upper() or None,
    }
    for source_field, target_field in {
        "OpnPric": "open",
        "HghPric": "high",
        "LwPric": "low",
        "ClsPric": "close",
        "PrvsClsgPric": "previous_close",
        "SttlmPric": "settlement_price",
    }.items():
        values[target_field] = _row_warning(
            warnings, target_field, _float_value(row.get(source_field, ""))
        )
    values["last"] = _row_warning(
        warnings, "last", _optional_float_value(row.get("LastPric", ""))
    )
    values["volume"] = _row_warning(
        warnings, "volume", _int_value(row.get("TtlTradgVol", ""))
    )
    values["turnover"] = _row_warning(
        warnings, "turnover", _float_value(row.get("TtlTrfVal", ""))
    )
    values["trades"] = _row_warning(
        warnings, "trades", _int_value(row.get("TtlNbOfTxsExctd", ""))
    )
    values["market_lot"] = _row_warning(
        warnings, "market_lot", _int_value(row.get("NewBrdLotQty", ""))
    )
    values["source_generation"] = archive.source_generation
    values["source_file"] = archive.path.name
    values["source_archive_sha256"] = archive.sha256
    values["retrieved_at_utc"] = archive.retrieved_at_utc
    values["parser_version"] = PARSER_VERSION
    return _validate_row(values, warnings)


def _validate_row(
    values: dict[str, object], warnings: list[str]
) -> dict[str, object]:
    if values.get("date") is None:
        warnings.append("missing or invalid date")
    if not values.get("symbol"):
        warnings.append("missing symbol")
    if not values.get("series"):
        warnings.append("missing series")
    volume = values.get("volume")
    if isinstance(volume, int) and volume < 0:
        warnings.append("negative volume")
    high = values.get("high")
    low = values.get("low")
    if isinstance(high, float) and isinstance(low, float) and high < low:
        warnings.append("high below low")
    values["validation_status"] = "ok" if not warnings else "warning"
    values["validation_warnings"] = "|".join(dict.fromkeys(warnings))
    return values


def parse_nse_cm_archive(
    archive: NseCmArchive,
) -> tuple[pl.DataFrame, dict[str, object]]:
    """Parse one archive to the normalized all-series daily schema."""
    columns, raw_rows = _read_archive_rows(archive.path)
    generation = detect_nse_cm_generation(columns)
    requested = archive.source_generation
    if requested == "legacy_v1" and generation != "legacy_v1":
        raise NseCmArchiveError(
            f"Expected legacy-v1 schema but detected {generation} in {archive.path}"
        )
    if requested == "legacy_v2" and generation != "legacy_v2":
        raise NseCmArchiveError(
            f"Expected legacy-v2 schema but detected {generation} in {archive.path}"
        )
    if requested.startswith("legacy_") and not generation.startswith("legacy_"):
        raise NseCmArchiveError(
            f"Expected legacy schema but detected {generation} in {archive.path}"
        )
    if requested == "udiff_v1" and generation != "udiff_v1":
        raise NseCmArchiveError(
            f"Expected UDiFF schema but detected {generation} in {archive.path}"
        )
    archive = NseCmArchive(
        archive.path,
        archive.trading_date,
        generation,
        archive.source_url,
        archive.sha256,
        archive.retrieved_at_utc,
    )
    normalized: list[dict[str, object]] = []
    skipped_rows = 0
    for row_number, row in enumerate(raw_rows, start=2):
        source_row_sha = hashlib.sha256(
            json.dumps(row, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        parser = _common_udiff_row if generation == "udiff_v1" else _common_legacy_row
        normalized_row = parser(row, row_number, source_row_sha, archive)
        normalized_row["source_row_number"] = row_number
        normalized_row["source_row_sha256"] = source_row_sha
        if normalized_row["date"] != archive.trading_date:
            skipped_rows += 1
            continue
        normalized.append(normalized_row)

    if not normalized:
        raise NseCmArchiveError(f"{archive.path} contained no rows for its trading date")
    frame = pl.DataFrame(normalized, schema_overrides={
        "date": pl.Date,
        "business_date": pl.Date,
        "open": pl.Float64,
        "high": pl.Float64,
        "low": pl.Float64,
        "close": pl.Float64,
        "last": pl.Float64,
        "previous_close": pl.Float64,
        "settlement_price": pl.Float64,
        "volume": pl.Int64,
        "turnover": pl.Float64,
        "trades": pl.Int64,
        "market_lot": pl.Int64,
    }).select(NORMALIZED_FIELDS)

    business_key = ["date", "exchange", "segment", "symbol", "series", "session_id"]
    value_columns = [
        "business_date", "isin", "exchange_instrument_id", "instrument_type",
        "instrument_name", "open", "high", "low", "close", "last",
        "previous_close", "settlement_price", "volume", "turnover", "trades",
        "market_lot",
    ]
    duplicate_rows = 0
    conflict_keys = 0
    result_rows: list[pl.DataFrame] = []
    for _, group in frame.sort("source_row_number").group_by(business_key, maintain_order=True):
        if group.height == 1:
            result_rows.append(group)
            continue
        distinct_values = group.select(*value_columns).unique()
        if distinct_values.height == 1:
            duplicate_rows += group.height - 1
            result_rows.append(group.head(1))
            continue
        conflict_keys += 1
        result_rows.append(group.with_columns(
            pl.lit("conflict").alias("validation_status"),
            (
                pl.when(pl.col("validation_warnings") == "")
                .then(pl.lit("logical key conflict"))
                .otherwise(pl.col("validation_warnings") + "|logical key conflict")
            ).alias("validation_warnings"),
        ))
    normalized_frame = pl.concat(result_rows, how="vertical_relaxed").sort(
        ["series", "symbol", "source_row_number"]
    )
    summary = {
        "source_generation": generation,
        "schema_fingerprint": hashlib.sha256(
            "|".join(column for column in columns if column).encode()
        ).hexdigest(),
        "source_columns": [column for column in columns if column],
        "raw_rows": len(raw_rows),
        "normalized_rows": normalized_frame.height,
        "wrong_date_rows": skipped_rows,
        "duplicate_rows": duplicate_rows,
        "conflict_keys": conflict_keys,
        "conflict_rows": int(
            normalized_frame.filter(pl.col("validation_status") == "conflict").height
        ),
        "warning_rows": int(
            normalized_frame.filter(pl.col("validation_status") == "warning").height
        ),
    }
    return normalized_frame, summary


def _daily_output_path(data_root: Path, trading_date: date) -> Path:
    return (
        data_root
        / f"provider={PROVIDER}"
        / "interval=1d"
        / f"year={trading_date.year}"
        / f"date={trading_date.isoformat()}.parquet"
    )


def _daily_manifest_path(output_path: Path) -> Path:
    return output_path.with_suffix(".manifest.json")


def write_nse_cm_daily_dataset(
    frame: pl.DataFrame,
    archive: NseCmArchive,
    parse_summary: dict[str, object],
    data_root: Path,
    strict: bool = False,
) -> tuple[Path, bool]:
    """Atomically write one canonical daily all-series dataset."""
    conflicts = int(parse_summary["conflict_rows"])
    if strict and (conflicts or int(parse_summary["wrong_date_rows"])):
        raise NseCmArchiveError(
            f"{archive.path} contains {conflicts} conflicts and "
            f"{parse_summary['wrong_date_rows']} wrong-date rows"
        )
    target = _daily_output_path(data_root, archive.trading_date)
    manifest_path = _daily_manifest_path(target)
    if target.exists() and manifest_path.exists():
        prior = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (
            prior.get("source_archive_sha256") == archive.sha256
            and prior.get("parser_version") == PARSER_VERSION
        ):
            if prior.get("target_sha256") != _sha256(target):
                raise NseCmArchiveError(f"Normalized dataset SHA-256 mismatch: {target}")
            return target, False
        if prior.get("source_archive_sha256") != archive.sha256:
            raise NseCmArchiveError(
                f"Daily dataset {target} exists from a different archive SHA-256"
            )

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".parquet.tmp")
    frame.write_parquet(temporary, compression="zstd")
    os.replace(temporary, target)
    target_sha = _sha256(target)
    manifest = {
        "schema_version": 1,
        "provider": PROVIDER,
        "interval": "1d",
        "trading_date": archive.trading_date.isoformat(),
        "source_generation": parse_summary["source_generation"],
        "source_file": archive.path.name,
        "source_url": archive.source_url,
        "source_archive_sha256": archive.sha256,
        "target_sha256": target_sha,
        "schema_fingerprint": parse_summary["schema_fingerprint"],
        "parser_version": PARSER_VERSION,
        "rows": frame.height,
        "source_rows": parse_summary["raw_rows"],
        "duplicate_rows": parse_summary["duplicate_rows"],
        "wrong_date_rows": parse_summary["wrong_date_rows"],
        "conflict_rows": conflicts,
        "warning_rows": parse_summary["warning_rows"],
        "retrieved_at_utc": archive.retrieved_at_utc,
        "generated_at_utc": datetime.now(UTC).isoformat(),
    }
    manifest_temp = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
    manifest_temp.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(manifest_temp, manifest_path)
    return target, True


def ingest_nse_cm_date(
    trading_date: date,
    archive_root: Path,
    data_root: Path,
    schema: str = "auto",
    strict: bool = False,
    dry_run: bool = False,
    refresh_archive: bool = False,
    local_file: Path | None = None,
) -> NseCmIngestResult:
    """Ingest one official NSE CM all-series trading-date archive."""
    if local_file is not None:
        archive = retain_local_nse_cm_archive(
            local_file, trading_date, archive_root, schema=schema
        )
    else:
        archive = download_nse_cm_archive(
            trading_date,
            archive_root,
            schema=schema,
            refresh=refresh_archive,
        )
    frame, parse_summary = parse_nse_cm_archive(archive)
    archive = NseCmArchive(
        archive.path,
        archive.trading_date,
        str(parse_summary["source_generation"]),
        archive.source_url,
        archive.sha256,
        archive.retrieved_at_utc,
    )
    _write_archive_manifest(archive, parse_summary)
    if dry_run:
        return NseCmIngestResult(
            trading_date,
            "dry_run",
            archive.path,
            _daily_output_path(data_root, trading_date),
            str(parse_summary["source_generation"]),
            int(parse_summary["raw_rows"]),
            frame.height,
            int(parse_summary["duplicate_rows"]),
            int(parse_summary["conflict_rows"]),
            int(parse_summary["warning_rows"]),
            [],
        )
    output_path, written = write_nse_cm_daily_dataset(
        frame, archive, parse_summary, data_root, strict=strict
    )
    return NseCmIngestResult(
        trading_date,
        "written" if written else "unchanged",
        archive.path,
        output_path,
        str(parse_summary["source_generation"]),
        int(parse_summary["raw_rows"]),
        frame.height,
        int(parse_summary["duplicate_rows"]),
        int(parse_summary["conflict_rows"]),
        int(parse_summary["warning_rows"]),
        [],
    )


def ingest_nse_cm_range(
    start: date,
    end: date,
    archive_root: Path,
    data_root: Path,
    schema: str = "auto",
    strict: bool = False,
    dry_run: bool = False,
    scan_all_dates: bool = False,
    refresh_archive: bool = False,
) -> NseCmRangeResult:
    """Ingest all candidate or all-calendar NSE CM dates in a range."""
    if start > end:
        raise NseCmArchiveError("start must be on or before end")
    results: list[NseCmIngestResult] = []
    current = start
    while current <= end:
        if scan_all_dates or is_nse_session_candidate(current):
            try:
                results.append(
                    ingest_nse_cm_date(
                        current,
                        archive_root,
                        data_root,
                        schema=schema,
                        strict=strict,
                        dry_run=dry_run,
                        refresh_archive=refresh_archive,
                    )
                )
            except NseCmFileNotFound as exc:
                results.append(NseCmIngestResult(
                    current, "not_published", None, None, None,
                    0, 0, 0, 0, 0, [str(exc)],
                ))
        current += timedelta(days=1)
    return NseCmRangeResult(results, start, end)


def write_nse_cm_run_summary(
    result: NseCmRangeResult, output: Path
) -> None:
    """Write a deterministic range-ingestion run summary."""
    by_status: dict[str, int] = {}
    for item in result.results:
        by_status[item.status] = by_status.get(item.status, 0) + 1
    summary = {
        "schema_version": 1,
        "provider": PROVIDER,
        "parser_version": PARSER_VERSION,
        "start": result.requested_start.isoformat(),
        "end": result.requested_end.isoformat(),
        "status_counts": dict(sorted(by_status.items())),
        "dates_checked": len(result.results),
        "raw_rows": sum(item.raw_rows for item in result.results),
        "normalized_rows": sum(item.output_rows for item in result.results),
        "duplicate_rows": sum(item.duplicate_rows for item in result.results),
        "conflict_rows": sum(item.conflict_rows for item in result.results),
        "warning_rows": sum(item.warning_rows for item in result.results),
        "results": [
            {
                "date": item.trading_date.isoformat(),
                "status": item.status,
                "source_generation": item.source_generation,
                "archive_path": str(item.archive_path) if item.archive_path else "",
                "output_path": str(item.output_path) if item.output_path else "",
                "raw_rows": item.raw_rows,
                "output_rows": item.output_rows,
                "duplicate_rows": item.duplicate_rows,
                "conflict_rows": item.conflict_rows,
                "warning_rows": item.warning_rows,
                "warnings": item.warnings,
            }
            for item in result.results
        ],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(temporary, output)
