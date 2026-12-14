"""Strict importer and validator for dated ordinary-share classification evidence.

Implements the SW-D01 and ST-D02 classification gate:
- Never infers instrument class from series (`EQ`), ISIN prefix, symbol/name
  heuristics, current lists, or undocumented MII codes (such as `SctyTpFlg`).
- Requires an explicit, documented source class column and explicit class map
  from an authorized dated export.
- Fails closed on missing dates, blank identities, unmapped/non-canonical class
  values, conflicting classifications, or incomplete coverage when required.
"""

import csv
import gzip
import hashlib
import io
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal, TextIO

import polars as pl
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from indian_equity_ai.reference.point_in_time_universe import read_exact_mii_membership
from indian_equity_ai.reference.swing_versions import evidence_sha256

Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

CanonicalInstrumentClass = Literal[
    "ordinary_share",
    "etf",
    "reit",
    "invit",
    "preference_share",
    "dvr_share",
    "warrant",
    "debt",
    "sovereign_gold_bond",
    "mutual_fund_unit",
    "idr",
    "other_non_ordinary",
]

CANONICAL_INSTRUMENT_CLASSES: frozenset[str] = frozenset({
    "ordinary_share",
    "etf",
    "reit",
    "invit",
    "preference_share",
    "dvr_share",
    "warrant",
    "debt",
    "sovereign_gold_bond",
    "mutual_fund_unit",
    "idr",
    "other_non_ordinary",
})

INSTRUMENT_CLASS_REQUIRED_COLUMNS: tuple[str, ...] = (
    "observation_date",
    "exchange",
    "segment",
    "isin",
    "series",
    "exchange_instrument_id",
    "instrument_class",
)

INSTRUMENT_CLASS_CANONICAL_COLUMNS: tuple[str, ...] = (
    *INSTRUMENT_CLASS_REQUIRED_COLUMNS,
    "source",
    "source_class_value",
    "source_ref",
)

# Columns that SW-D01 and ST-D02 explicitly prohibit using to infer class.
FORBIDDEN_CLASS_PROXY_COLUMNS: frozenset[str] = frozenset({
    "series",
    "sctysrs",
    "isin",
    "symbol",
    "tckrsymb",
    "instrument_name",
    "fininstrmnm",
    "sctytpflg",
})


class InstrumentClassValidationError(ValueError):
    """Raised when instrument-class evidence violates strict qualification rules."""


class InstrumentClassColumns(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    isin: Reference
    series: Reference
    exchange_instrument_id: Reference
    instrument_class: Reference
    exchange: Reference | None = None
    segment: Reference | None = None

    @model_validator(mode="after")
    def reject_inference_proxies(self) -> "InstrumentClassColumns":
        class_col = self.instrument_class.casefold()
        if class_col in FORBIDDEN_CLASS_PROXY_COLUMNS:
            raise ValueError(
                f"instrument_class column {self.instrument_class!r} is a prohibited "
                "heuristic/proxy column under SW-D01/ST-D02"
            )
        if class_col in {
            self.series.casefold(),
            self.isin.casefold(),
            self.exchange_instrument_id.casefold(),
        }:
            raise ValueError(
                "instrument_class must come from a dedicated documented classification column"
            )
        return self


class InstrumentClassImportSpec(BaseModel):
    """Strict, versioned mapping from an authorized dated export to canonical CSV."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    source: Reference
    source_ref: Reference
    date_column: Reference | None = None
    date_format: Reference | None = None
    default_exchange: Literal["NSE"] | None = None
    default_segment: Literal["CM"] | None = None
    columns: InstrumentClassColumns
    class_map: dict[Reference, CanonicalInstrumentClass]

    @model_validator(mode="after")
    def validate_spec(self) -> "InstrumentClassImportSpec":
        if not self.class_map:
            raise ValueError("class_map must contain at least one explicit source class mapping")
        if self.columns.exchange is None and self.default_exchange is None:
            raise ValueError("Provide either columns.exchange or default_exchange='NSE'")
        if self.columns.segment is None and self.default_segment is None:
            raise ValueError("Provide either columns.segment or default_segment='CM'")
        return self


class MiiClassCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    observation_date: date
    mii_snapshot_present: bool
    eligible_mii_members: int | None
    covered_mii_members: int
    ordinary_share_members: int
    non_ordinary_members: int
    missing_mii_members: int | None
    missing_identities: tuple[str, ...] = ()


class InstrumentClassAuditReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    input_sha256: str
    spec_sha256: str | None
    output_sha256: str | None
    observation_dates: tuple[str, ...]
    total_rows: int
    eq_rows: int
    duplicate_rows: int
    non_nse_cm_rows_skipped: int
    class_counts: dict[str, int]
    eq_class_counts: dict[str, int]
    mii_coverage: tuple[MiiClassCoverage, ...] = ()
    complete_mii_coverage: bool | None = None


def _open_csv(path: Path) -> TextIO:
    if path.suffix.casefold() == ".gz":
        return gzip.open(path, "rt", newline="", encoding="utf-8-sig")
    return path.open("r", newline="", encoding="utf-8-sig")


def _parse_date(raw: str, date_format: str | None, line_number: int) -> date:
    text = raw.strip()
    if not text:
        raise InstrumentClassValidationError(f"Line {line_number}: missing observation date")
    try:
        if date_format is None:
            return date.fromisoformat(text)
        return datetime.strptime(text, date_format).date()
    except ValueError as exc:
        raise InstrumentClassValidationError(
            f"Line {line_number}: invalid date {text!r}: {exc}"
        ) from exc


def _audit_mii_coverage(
    rows_by_date: dict[date, dict[tuple[str, str], str]],
    status_file: Path,
    dates: list[date],
) -> tuple[list[MiiClassCoverage], bool]:
    if not dates:
        return [], False
    members_by_date = read_exact_mii_membership(status_file, min(dates), max(dates), ("EQ",))
    coverage: list[MiiClassCoverage] = []
    all_complete = True
    for day in sorted(dates):
        frame = members_by_date.get(day)
        eq_classes = rows_by_date.get(day, {})
        if frame is None:
            all_complete = False
            coverage.append(MiiClassCoverage(
                observation_date=day,
                mii_snapshot_present=False,
                eligible_mii_members=None,
                covered_mii_members=0,
                ordinary_share_members=0,
                non_ordinary_members=0,
                missing_mii_members=None,
                missing_identities=(),
            ))
            continue
        eligible_rows = frame.filter(pl.col("membership_status") == "eligible").sort(
            "canonical_identity"
        )
        covered = 0
        ordinary = 0
        non_ordinary = 0
        missing: list[str] = []
        for member in eligible_rows.iter_rows(named=True):
            isin = str(member["isin"] or "").strip().upper()
            instrument_id = str(member["exchange_instrument_id"] or "").strip()
            if not isin or not instrument_id:
                missing.append(f"{member['canonical_identity']}|<unknown_exact_identity>")
                continue
            cls = eq_classes.get((isin, instrument_id))
            if cls is None:
                missing.append(f"{isin}|{instrument_id}|{member['symbol_at_decision']}")
            else:
                covered += 1
                if cls == "ordinary_share":
                    ordinary += 1
                else:
                    non_ordinary += 1
        if missing:
            all_complete = False
        coverage.append(MiiClassCoverage(
            observation_date=day,
            mii_snapshot_present=True,
            eligible_mii_members=eligible_rows.height,
            covered_mii_members=covered,
            ordinary_share_members=ordinary,
            non_ordinary_members=non_ordinary,
            missing_mii_members=len(missing),
            missing_identities=tuple(missing),
        ))
    return coverage, all_complete


def _format_canonical_csv(records: list[dict[str, str]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer,
        fieldnames=INSTRUMENT_CLASS_CANONICAL_COLUMNS,
        lineterminator="\n",
    )
    writer.writeheader()
    for row in records:
        writer.writerow(row)
    return buffer.getvalue().encode("utf-8")


def import_instrument_class_export(
    input_path: Path,
    spec_path: Path,
    output_path: Path,
    *,
    observation_date: date | None = None,
    status_file: Path | None = None,
    require_complete_coverage: bool = False,
) -> InstrumentClassAuditReport:
    """Import an authorized dated vendor export into strict canonical ST-02 CSV."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Authorized instrument-class export not found: {input_path}")
    if output_path.exists():
        raise FileExistsError(f"Output instrument-class CSV already exists: {output_path}")
    if require_complete_coverage and status_file is None:
        raise InstrumentClassValidationError(
            "require_complete_coverage requires --status-observations"
        )

    spec_bytes = spec_path.read_bytes()
    try:
        spec = InstrumentClassImportSpec.model_validate_json(spec_bytes)
    except ValueError as exc:
        raise InstrumentClassValidationError(f"Invalid instrument-class spec: {exc}") from exc

    if spec.date_column is None and observation_date is None:
        raise InstrumentClassValidationError(
            "Provide date_column in spec or explicit --observation-date (never inferred)"
        )

    required_cols = {
        spec.columns.isin,
        spec.columns.series,
        spec.columns.exchange_instrument_id,
        spec.columns.instrument_class,
    }
    if spec.date_column is not None:
        required_cols.add(spec.date_column)
    if spec.columns.exchange is not None:
        required_cols.add(spec.columns.exchange)
    if spec.columns.segment is not None:
        required_cols.add(spec.columns.segment)

    normalized_class_map = {key.strip(): value for key, value in spec.class_map.items()}
    seen: dict[tuple[date, str, str, str, str, str], dict[str, str]] = {}
    eq_by_date: dict[date, dict[tuple[str, str], str]] = {}
    duplicate_rows = 0
    non_nse_cm_skipped = 0

    with _open_csv(input_path) as handle:
        reader = csv.DictReader(handle)
        header = set(reader.fieldnames or ())
        missing_cols = sorted(required_cols - header)
        if missing_cols:
            raise InstrumentClassValidationError(
                f"Authorized export missing mapped columns: {missing_cols}"
            )
        for line_number, row in enumerate(reader, start=2):
            if None in row or any(row.get(col) is None for col in required_cols):
                raise InstrumentClassValidationError(
                    f"Line {line_number}: malformed or ragged CSV row"
                )
            row_date = (
                _parse_date(row[spec.date_column], spec.date_format, line_number)
                if spec.date_column is not None
                else observation_date
            )
            assert row_date is not None
            if observation_date is not None and row_date != observation_date:
                continue

            exchange = (
                row[spec.columns.exchange].strip().upper()
                if spec.columns.exchange is not None
                else str(spec.default_exchange)
            )
            segment = (
                row[spec.columns.segment].strip().upper()
                if spec.columns.segment is not None
                else str(spec.default_segment)
            )
            if not exchange or not segment:
                raise InstrumentClassValidationError(
                    f"Line {line_number}: blank exchange or segment"
                )
            if (exchange, segment) != ("NSE", "CM"):
                non_nse_cm_skipped += 1
                continue

            isin = row[spec.columns.isin].strip().upper()
            series = row[spec.columns.series].strip().upper()
            instrument_id = row[spec.columns.exchange_instrument_id].strip()
            raw_class = row[spec.columns.instrument_class].strip()
            if not isin or not series or not instrument_id:
                raise InstrumentClassValidationError(
                    f"Line {line_number}: blank isin, series, or exchange_instrument_id"
                )
            if not raw_class:
                raise InstrumentClassValidationError(
                    f"Line {line_number}: blank instrument_class for {isin}|{series}|{instrument_id}"
                )
            canonical_class = normalized_class_map.get(raw_class)
            if canonical_class is None:
                raise InstrumentClassValidationError(
                    f"Line {line_number}: unmapped source instrument class {raw_class!r} "
                    f"for {isin}|{series}|{instrument_id}"
                )

            key = (row_date, exchange, segment, isin, series, instrument_id)
            record = {
                "observation_date": row_date.isoformat(),
                "exchange": exchange,
                "segment": segment,
                "isin": isin,
                "series": series,
                "exchange_instrument_id": instrument_id,
                "instrument_class": canonical_class,
                "source": spec.source,
                "source_class_value": raw_class,
                "source_ref": spec.source_ref,
            }
            prior = seen.get(key)
            if prior is not None:
                if (
                    prior["instrument_class"] != canonical_class
                    or prior["source_class_value"] != raw_class
                ):
                    raise InstrumentClassValidationError(
                        f"Line {line_number}: conflicting instrument class for {key}: "
                        f"{prior['instrument_class']} ({prior['source_class_value']!r}) vs "
                        f"{canonical_class} ({raw_class!r})"
                    )
                duplicate_rows += 1
                continue
            seen[key] = record
            if series == "EQ":
                eq_by_date.setdefault(row_date, {})[(isin, instrument_id)] = canonical_class

    if not seen:
        raise InstrumentClassValidationError(
            "Authorized export produced zero valid NSE CM instrument-class rows"
        )

    ordered_keys = sorted(seen)
    ordered_rows = [seen[key] for key in ordered_keys]
    dates = sorted({key[0] for key in ordered_keys})

    mii_coverage: list[MiiClassCoverage] = []
    complete_mii: bool | None = None
    if status_file is not None:
        target_dates = [observation_date] if observation_date is not None else dates
        mii_coverage, complete_mii = _audit_mii_coverage(eq_by_date, status_file, target_dates)
        if require_complete_coverage and not complete_mii:
            gaps = [
                f"{item.observation_date}: "
                + (
                    "missing MII snapshot"
                    if not item.mii_snapshot_present
                    else f"{item.missing_mii_members} unclassified eligible EQ members"
                )
                for item in mii_coverage
                if not item.mii_snapshot_present or (item.missing_mii_members or 0) > 0
            ]
            raise InstrumentClassValidationError(
                "Incomplete MII EQ instrument-class coverage: " + "; ".join(gaps)
            )

    payload = _format_canonical_csv(ordered_rows)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("xb") as handle:
        handle.write(payload)

    class_counts = Counter(row["instrument_class"] for row in ordered_rows)
    eq_class_counts = Counter(
        row["instrument_class"] for row in ordered_rows if row["series"] == "EQ"
    )
    return InstrumentClassAuditReport(
        schema_version=1,
        input_sha256=evidence_sha256(input_path),
        spec_sha256=hashlib.sha256(spec_bytes).hexdigest(),
        output_sha256=hashlib.sha256(payload).hexdigest(),
        observation_dates=tuple(day.isoformat() for day in dates),
        total_rows=len(ordered_rows),
        eq_rows=sum(eq_class_counts.values()),
        duplicate_rows=duplicate_rows,
        non_nse_cm_rows_skipped=non_nse_cm_skipped,
        class_counts=dict(sorted(class_counts.items())),
        eq_class_counts=dict(sorted(eq_class_counts.items())),
        mii_coverage=tuple(mii_coverage),
        complete_mii_coverage=complete_mii,
    )


def _parse_canonical_class_csv(
    path: Path,
    *,
    start: date | None = None,
    end: date | None = None,
) -> tuple[
    dict[tuple[date, str, str, str, str, str], str],
    dict[date, dict[tuple[str, str], str]],
    int,
    int,
]:
    if not path.is_file():
        raise FileNotFoundError(f"Instrument-class CSV not found: {path}")
    seen: dict[tuple[date, str, str, str, str, str], str] = {}
    eq_by_date: dict[date, dict[tuple[str, str], str]] = {}
    duplicate_rows = 0
    non_nse_cm_skipped = 0

    with _open_csv(path) as handle:
        reader = csv.DictReader(handle)
        header = set(reader.fieldnames or ())
        missing = sorted(set(INSTRUMENT_CLASS_REQUIRED_COLUMNS) - header)
        if missing:
            raise InstrumentClassValidationError(
                f"Instrument-class CSV missing columns: {missing}"
            )
        for line_number, row in enumerate(reader, start=2):
            if None in row or any(
                row.get(col) is None for col in INSTRUMENT_CLASS_REQUIRED_COLUMNS
            ):
                raise InstrumentClassValidationError(
                    f"Line {line_number}: malformed or ragged CSV row"
                )
            row_date = _parse_date(row["observation_date"], None, line_number)
            if start is not None and row_date < start:
                continue
            if end is not None and row_date > end:
                continue
            exchange = row["exchange"].strip().upper()
            segment = row["segment"].strip().upper()
            isin = row["isin"].strip().upper()
            series = row["series"].strip().upper()
            instrument_id = row["exchange_instrument_id"].strip()
            value = row["instrument_class"].strip().lower()
            if not exchange or not segment or not isin or not series or not instrument_id:
                raise InstrumentClassValidationError(
                    f"Line {line_number}: blank identity column in instrument-class CSV"
                )
            if value not in CANONICAL_INSTRUMENT_CLASSES:
                raise InstrumentClassValidationError(
                    f"Line {line_number}: invalid canonical instrument_class {value!r}; "
                    f"expected one of {sorted(CANONICAL_INSTRUMENT_CLASSES)}"
                )
            if (exchange, segment) != ("NSE", "CM"):
                non_nse_cm_skipped += 1
                continue
            key = (row_date, exchange, segment, isin, series, instrument_id)
            prior = seen.get(key)
            if prior is not None:
                if prior != value:
                    raise InstrumentClassValidationError(
                        f"Line {line_number}: conflicting instrument class for {key}: "
                        f"{prior} vs {value}"
                    )
                duplicate_rows += 1
                continue
            seen[key] = value
            if series == "EQ":
                eq_by_date.setdefault(row_date, {})[(isin, instrument_id)] = value
    return seen, eq_by_date, duplicate_rows, non_nse_cm_skipped


def validate_instrument_class_csv(
    path: Path,
    *,
    as_of: date | None = None,
    status_file: Path | None = None,
    require_complete_coverage: bool = False,
) -> InstrumentClassAuditReport:
    """Strictly validate a canonical ST-02 instrument-class CSV."""
    if require_complete_coverage and status_file is None:
        raise InstrumentClassValidationError(
            "require_complete_coverage requires --status-observations"
        )
    seen, eq_by_date, duplicate_rows, non_nse_cm_skipped = _parse_canonical_class_csv(
        path, start=as_of, end=as_of
    )
    if not seen:
        suffix = f" for {as_of}" if as_of is not None else ""
        raise InstrumentClassValidationError(
            f"No exact-date NSE CM instrument-class observations found{suffix}"
        )

    dates = sorted({key[0] for key in seen})
    mii_coverage: list[MiiClassCoverage] = []
    complete_mii: bool | None = None
    if status_file is not None:
        target_dates = [as_of] if as_of is not None else dates
        mii_coverage, complete_mii = _audit_mii_coverage(eq_by_date, status_file, target_dates)
        if require_complete_coverage and not complete_mii:
            gaps = [
                f"{item.observation_date}: "
                + (
                    "missing MII snapshot"
                    if not item.mii_snapshot_present
                    else f"{item.missing_mii_members} unclassified eligible EQ members"
                )
                for item in mii_coverage
                if not item.mii_snapshot_present or (item.missing_mii_members or 0) > 0
            ]
            raise InstrumentClassValidationError(
                "Incomplete MII EQ instrument-class coverage: " + "; ".join(gaps)
            )

    class_counts = Counter(seen.values())
    eq_class_counts = Counter(
        value for key, value in seen.items() if key[4] == "EQ"
    )
    return InstrumentClassAuditReport(
        schema_version=1,
        input_sha256=evidence_sha256(path),
        spec_sha256=None,
        output_sha256=None,
        observation_dates=tuple(day.isoformat() for day in dates),
        total_rows=len(seen),
        eq_rows=sum(eq_class_counts.values()),
        duplicate_rows=duplicate_rows,
        non_nse_cm_rows_skipped=non_nse_cm_skipped,
        class_counts=dict(sorted(class_counts.items())),
        eq_class_counts=dict(sorted(eq_class_counts.items())),
        mii_coverage=tuple(mii_coverage),
        complete_mii_coverage=complete_mii,
    )


def read_instrument_class_map(path: Path, as_of: date) -> dict[tuple[str, str], str]:
    """Read and strictly validate exact-date NSE CM EQ instrument classes for ST-02."""
    _, eq_by_date, _, _ = _parse_canonical_class_csv(path, start=as_of, end=as_of)
    classes = eq_by_date.get(as_of, {})
    if not classes:
        raise InstrumentClassValidationError(
            f"No exact-date NSE CM EQ instrument-class observations for {as_of}"
        )
    return classes


def read_instrument_class_maps_by_date(
    path: Path, start: date, end: date
) -> dict[date, dict[tuple[str, str], str]]:
    """Read and strictly validate NSE CM EQ instrument classes across a date range."""
    _, eq_by_date, _, _ = _parse_canonical_class_csv(path, start=start, end=end)
    return eq_by_date
