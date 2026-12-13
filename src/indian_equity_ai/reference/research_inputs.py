"""Build an identity-safe NSE CM EQ panel for research preflight."""

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

from indian_equity_ai.reference.adjusted_returns import (
    ADJUSTED_PRICE_COLUMNS,
    RAW_PRICE_COLUMNS,
)
from indian_equity_ai.reference.corporate_action_gap_audit import (
    read_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    CorporateActionIdentityResolution,
)
from indian_equity_ai.reference.corporate_actions import (
    CorporateAction,
    build_price_adjustment_factors,
    read_corporate_actions_csv,
)
from indian_equity_ai.reference.point_in_time_universe import (
    UniversePolicy,
    build_point_in_time_universe,
    write_universe_summary,
)

SCHEMA_VERSION = 1
PROVIDER = "nse_cm_all_series"
SERIES = "EQ"
RAW_FIELDS = [
    "date",
    "symbol",
    "series",
    "isin",
    "exchange_instrument_id",
    "session_id",
    "source_file",
    "source_archive_sha256",
    "source_row_number",
    "source_row_sha256",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "turnover",
    "trades",
]
PANEL_FIELDS = [
    "decision_date",
    "date",
    "exchange",
    "segment",
    "isin",
    "series",
    "symbol",
    "exchange_instrument_id",
    "decision_symbol",
    "decision_exchange_instrument_id",
    "membership_status",
    "eligibility_reason",
    "status_observation_date",
    "status_evidence_complete",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "turnover",
    "trades",
    "adjustment_factor",
    "adjusted_open",
    "adjusted_high",
    "adjusted_low",
    "adjusted_close",
    "applied_action_ids",
    "session_id",
    "source_file",
    "source_archive_sha256",
    "source_row_number",
    "source_row_sha256",
]
BOOLEAN_PANEL_FIELDS = {"status_evidence_complete"}
DATE_PANEL_FIELDS = {"decision_date", "date", "status_observation_date"}
INTEGER_PANEL_FIELDS = {"volume", "trades", "source_row_number"}
FLOAT_PANEL_FIELDS = {
    "open", "high", "low", "close", "turnover", "adjustment_factor",
    "adjusted_open", "adjusted_high", "adjusted_low", "adjusted_close",
}


class ResearchInputPreflightError(RuntimeError):
    """Raised when coverage or identity evidence fails a preflight gate."""


@dataclass(frozen=True, slots=True)
class ResearchInputBuildResult:
    rows: pl.DataFrame
    output_path: Path
    universe_output_dir: Path
    summary: dict[str, object]


@dataclass(frozen=True, slots=True)
class ResolvedCorporateAction:
    """One action linked to exact event identity evidence."""

    action: CorporateAction
    resolution: CorporateActionIdentityResolution
    exchange_instrument_id: str


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _partition_path(data_dir: Path, day: date) -> Path:
    return (
        data_dir
        / f"provider={PROVIDER}"
        / "interval=1d"
        / f"year={day.year}"
        / f"date={day.isoformat()}.parquet"
    )


def _market_dates(data_dir: Path) -> list[date]:
    root = data_dir / f"provider={PROVIDER}" / "interval=1d"
    return sorted(
        date.fromisoformat(path.stem.removeprefix("date="))
        for path in root.glob("year=*/date=*.parquet")
    )


def read_expected_session_dates(path: Path) -> list[date]:
    """Read one exact ISO session date per line or a CSV containing `date`."""
    values: list[date] = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        first = handle.read(1)
        handle.seek(0)
        if "," in (first + handle.readline()):
            handle.seek(0)
            frame = pl.read_csv(handle)
            date_column = "date" if "date" in frame.columns else frame.columns[0]
            raw_values = frame[date_column].cast(pl.String).drop_nulls().to_list()
        else:
            raw_values = [
                line.strip()
                for line in handle
                if line.strip() and not line.lstrip().startswith("#")
            ]
    for value in raw_values:
        try:
            values.append(date.fromisoformat(str(value).strip()))
        except ValueError as exc:
            raise ValueError(f"Invalid expected session date: {value}") from exc
    return sorted(set(values))


def _read_status_dates(path: Path, start: date, end: date) -> set[date]:
    return set(
        pl.scan_csv(path, try_parse_dates=True, schema_overrides={
            "observation_date": pl.Date,
        })
        .select("observation_date")
        .filter(
            (pl.col("observation_date") >= start)
            & (pl.col("observation_date") <= end)
        )
        .collect()["observation_date"]
        .to_list()
    )


def _read_raw_partitions(paths: list[Path]) -> pl.DataFrame:
    schema = {
        "date": pl.Date,
        "symbol": pl.String,
        "series": pl.String,
        "isin": pl.String,
        "exchange_instrument_id": pl.String,
        "session_id": pl.String,
        "source_file": pl.String,
        "source_archive_sha256": pl.String,
        "source_row_number": pl.Int64,
        "source_row_sha256": pl.String,
        "open": pl.Float64,
        "high": pl.Float64,
        "low": pl.Float64,
        "close": pl.Float64,
        "volume": pl.Int64,
        "turnover": pl.Float64,
        "trades": pl.Int64,
    }
    frames = []
    for path in paths:
        frame = (
            pl.scan_parquet(
                str(path),
                hive_partitioning=False,
                schema=schema,
                extra_columns="ignore",
                cast_options=pl.ScanCastOptions(integer_cast="allow-float"),
            )
            .select(*RAW_FIELDS)
            .collect()
        )
        expected_date = date.fromisoformat(path.stem.removeprefix("date="))
        unexpected_dates = set(frame["date"].to_list()) - {expected_date}
        if unexpected_dates:
            raise ResearchInputPreflightError(
                f"Date-partition mismatch in {path}: "
                + ", ".join(sorted(day.isoformat() for day in unexpected_dates))
            )
        frames.append(frame)
    return (
        pl.concat(frames, how="vertical_relaxed")
        .filter((pl.col("series") == SERIES) & (pl.col("isin").is_not_null()))
        .with_columns(pl.col("isin").str.strip_chars().str.to_uppercase())
    )


def _assert_unique_market_identities(frame: pl.DataFrame) -> None:
    duplicates = (
        frame.group_by(["date", "isin", "series"])
        .len()
        .filter(pl.col("len") > 1)
        .sort(["date", "isin", "series"])
    )
    if duplicates.height:
        examples = [
            f"{row['date']}|{row['isin']}|{row['series']}({row['len']})"
            for row in duplicates.head(5).iter_rows(named=True)
        ]
        raise ResearchInputPreflightError(
            "Ambiguous raw date/ISIN/series duplicates: " + ", ".join(examples)
        )


def _eligible_market_rows(
    universe_rows: list[pl.DataFrame],
    raw: pl.DataFrame,
) -> tuple[pl.DataFrame, dict[str, int]]:
    if universe_rows:
        universe = pl.concat(universe_rows, how="vertical_relaxed")
    else:
        universe = pl.DataFrame()
    eligible = universe.filter(pl.col("membership_status") == "eligible")
    rows: list[dict[str, object]] = []
    exclusions = {
        "eligible_without_market_bar": 0,
        "market_identity_mismatch": 0,
        "membership_not_eligible": universe.height - eligible.height,
    }
    for member in eligible.sort(["trade_date", "isin"]).iter_rows(named=True):
        candidates = raw.filter(
            (pl.col("date") == member["trade_date"])
            & (pl.col("isin") == member["isin"])
            & (pl.col("series") == member["series"])
        )
        if candidates.is_empty():
            exclusions["eligible_without_market_bar"] += 1
            continue
        expected_id = member["exchange_instrument_id"]
        if expected_id:
            candidates = candidates.filter(
                pl.col("exchange_instrument_id") == expected_id
            )
        expected_symbol = member["symbol_at_decision"]
        if expected_symbol:
            candidates = candidates.filter(pl.col("symbol") == expected_symbol)
        if candidates.height != 1:
            exclusions["market_identity_mismatch"] += 1
            continue
        market = candidates.row(0, named=True)
        rows.append({
            "decision_date": member["decision_date"],
            "date": member["trade_date"],
            "exchange": "NSE",
            "segment": "CM",
            "isin": member["isin"],
            "series": member["series"],
            "symbol": market["symbol"],
            "exchange_instrument_id": market["exchange_instrument_id"],
            "decision_symbol": member["symbol_at_decision"],
            "decision_exchange_instrument_id": member["exchange_instrument_id"],
            "membership_status": member["membership_status"],
            "eligibility_reason": member["eligibility_reason"],
            "status_observation_date": member["status_observation_date"],
            "status_evidence_complete": member["status_evidence_complete"],
            **{name: market[name] for name in RAW_PRICE_COLUMNS},
            "volume": market["volume"],
            "turnover": market["turnover"],
            "trades": market["trades"],
            "session_id": market["session_id"],
            "source_file": market["source_file"],
            "source_archive_sha256": market["source_archive_sha256"],
            "source_row_number": market["source_row_number"],
            "source_row_sha256": market["source_row_sha256"],
        })
    frame = (
        pl.DataFrame(rows)
        if rows
        else pl.DataFrame(schema={
            name: (
                pl.Date
                if name in DATE_PANEL_FIELDS
                else pl.Boolean
                if name in BOOLEAN_PANEL_FIELDS
                else pl.Int64
                if name in INTEGER_PANEL_FIELDS
                else pl.Float64
                if name in FLOAT_PANEL_FIELDS
                else pl.String
            )
            for name in PANEL_FIELDS
            if name not in {"adjustment_factor", "applied_action_ids", *ADJUSTED_PRICE_COLUMNS}
        })
    )
    return frame, exclusions


def _resolved_actions(
    actions: list[CorporateAction],
    resolutions: list[CorporateActionIdentityResolution],
) -> tuple[list[ResolvedCorporateAction], dict[str, int], list[str], list[str]]:
    by_id: dict[str, list[CorporateActionIdentityResolution]] = {}
    for resolution in resolutions:
        by_id.setdefault(resolution.event_id, []).append(resolution)
    resolved: list[ResolvedCorporateAction] = []
    counts = {
        "excluded_non_split_bonus": 0,
        "excluded_missing_exact_identity": 0,
        "unresolved_actions": 0,
        "conflicting_resolutions": 0,
        "resolved_but_not_eq": 0,
        "missing_exact_event_instrument_id": 0,
        "conflicting_exact_event_instrument_ids": 0,
        "missing_exact_event_market_row": 0,
        "conflicting_exact_event_market_rows": 0,
    }
    excluded_ids: list[str] = []
    unresolved_ids: list[str] = []
    for action in actions:
        if action.action_type not in {"split", "bonus"}:
            counts["excluded_non_split_bonus"] += 1
            excluded_ids.append(action.event_id)
            continue
        matches = by_id.get(action.event_id, [])
        if len(matches) > 1:
            distinct = {
                (
                    item.resolution_status,
                    item.resolved_symbol,
                    item.series,
                    item.isin,
                )
                for item in matches
            }
            if len(distinct) > 1:
                counts["conflicting_resolutions"] += 1
                excluded_ids.append(action.event_id)
                continue
        resolution = matches[0] if matches else None
        if resolution is None or not resolution.resolution_status.startswith("resolved_"):
            counts["unresolved_actions"] += 1
            unresolved_ids.append(action.event_id)
            excluded_ids.append(action.event_id)
            continue
        if resolution.series.upper() != SERIES or (action.series or "").upper() != SERIES:
            counts["resolved_but_not_eq"] += 1
            excluded_ids.append(action.event_id)
            continue
        if (
            resolution.symbol.upper() != action.symbol.upper()
            or resolution.series.upper() != (action.series or "").upper()
            or not resolution.resolved_symbol
        ):
            counts["excluded_missing_exact_identity"] += 1
            excluded_ids.append(action.event_id)
            continue
        if not resolution.isin:
            counts["excluded_missing_exact_identity"] += 1
            excluded_ids.append(action.event_id)
            continue
        if (
            action.isin
            and action.isin.upper() != resolution.isin.upper()
        ):
            counts["excluded_missing_exact_identity"] += 1
            excluded_ids.append(action.event_id)
            continue
        instrument_ids = tuple(sorted({
            value.strip()
            for value in resolution.exchange_instrument_ids
            if value.strip()
        }))
        if not instrument_ids:
            counts["missing_exact_event_instrument_id"] += 1
            excluded_ids.append(action.event_id)
            continue
        if len(instrument_ids) > 1:
            counts["conflicting_exact_event_instrument_ids"] += 1
            excluded_ids.append(action.event_id)
            continue
        resolved.append(ResolvedCorporateAction(
            action=action,
            resolution=resolution,
            exchange_instrument_id=instrument_ids[0],
        ))
    return (
        resolved,
        counts,
        sorted(set(excluded_ids)),
        sorted(set(unresolved_ids)),
    )


def _validate_action_market_evidence(
    actions: list[ResolvedCorporateAction],
    raw: pl.DataFrame,
    panel_start: date,
    panel_end: date,
    counts: dict[str, int],
    excluded_ids: list[str],
) -> tuple[list[ResolvedCorporateAction], list[dict[str, object]]]:
    """Confirm every action's resolved event identity on its exact market row."""
    validated: list[ResolvedCorporateAction] = []
    evidence: list[dict[str, object]] = []
    for matched in actions:
        action = matched.action
        resolution = matched.resolution
        if action.ex_date > panel_end or action.ex_date <= panel_start:
            continue
        exact = raw.filter(
            (pl.col("date") == action.ex_date)
            & (pl.col("symbol") == resolution.resolved_symbol.upper())
            & (pl.col("series") == resolution.series.upper())
            & (pl.col("isin") == resolution.isin.upper())
            & (
                pl.col("exchange_instrument_id")
                == matched.exchange_instrument_id
            )
        )
        if exact.height == 0:
            counts["missing_exact_event_market_row"] += 1
            excluded_ids.append(action.event_id)
            continue
        if exact.height > 1:
            counts["conflicting_exact_event_market_rows"] += 1
            excluded_ids.append(action.event_id)
            continue
        by_instrument = raw.filter(
            (pl.col("date") == action.ex_date)
            & (pl.col("series") == resolution.series.upper())
            & (
                pl.col("exchange_instrument_id")
                == matched.exchange_instrument_id
            )
        )
        if by_instrument.height > 1:
            counts["conflicting_exact_event_market_rows"] += 1
            excluded_ids.append(action.event_id)
            continue
        market = exact.row(0, named=True)
        validated.append(matched)
        evidence.append({
            "event_id": action.event_id,
            "ex_date": action.ex_date.isoformat(),
            "action_symbol": action.symbol,
            "action_series": action.series or "",
            "canonical_action_isin": action.isin or "",
            "resolved_symbol": resolution.resolved_symbol,
            "resolved_isin": resolution.isin,
            "resolved_series": resolution.series,
            "exchange_instrument_id": matched.exchange_instrument_id,
            "market_symbol": market["symbol"],
            "market_isin": market["isin"],
            "market_source_row_number": market["source_row_number"],
            "market_source_row_sha256": market["source_row_sha256"],
        })
    return validated, evidence


def _apply_actions(
    panel: pl.DataFrame,
    actions: list[ResolvedCorporateAction],
) -> pl.DataFrame:
    if panel.is_empty():
        return panel.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("adjustment_factor"),
            *(pl.lit(None, dtype=pl.Float64).alias(name) for name in ADJUSTED_PRICE_COLUMNS),
            pl.lit("", dtype=pl.String).alias("applied_action_ids"),
        ).select(*PANEL_FIELDS)
    as_of = panel["date"].max()
    frames: list[pl.DataFrame] = []
    for identity, group in panel.group_by(
        ["exchange_instrument_id", "series"], maintain_order=True
    ):
        del identity
        instrument_id, series = (
            group["exchange_instrument_id"][0],
            group["series"][0],
        )
        duplicate_dates = (
            group.group_by("date").len().filter(pl.col("len") > 1).sort("date")
        )
        if duplicate_dates.height:
            examples = ", ".join(
                day.isoformat() for day in duplicate_dates["date"].head(5).to_list()
            )
            raise ResearchInputPreflightError(
                "Ambiguous panel date/exchange-instrument-ID/series rows for "
                f"{instrument_id}/{series}: {examples}"
            )
        matched = sorted(
            (
                item.action
                for item in actions
                if item.exchange_instrument_id == instrument_id
                and item.resolution.series.upper() == series.upper()
            ),
            key=lambda action: (action.ex_date, action.event_id),
        )
        dates = group["date"].to_list()
        factors = build_price_adjustment_factors(dates, matched, as_of_date=as_of)
        adjusted = group.sort("date").with_columns(
            pl.Series(
                "adjustment_factor",
                [float(factors[day]) for day in sorted(dates)],
                dtype=pl.Float64,
            ),
            pl.Series(
                "applied_action_ids",
                [
                    ";".join(
                        action.event_id
                        for action in matched
                        if day < action.ex_date and action.ex_date <= as_of
                    )
                    for day in sorted(dates)
                ],
                dtype=pl.String,
            ),
        )
        for raw_column, adjusted_column in zip(
            RAW_PRICE_COLUMNS, ADJUSTED_PRICE_COLUMNS, strict=True
        ):
            adjusted = adjusted.with_columns(
                (pl.col(raw_column) * pl.col("adjustment_factor")).alias(adjusted_column)
            )
        frames.append(adjusted)
    return pl.concat(frames, how="vertical_relaxed").sort(
        ["date", "isin", "series"]
    ).select(*PANEL_FIELDS)


def _source_evidence(paths: list[Path]) -> list[dict[str, object]]:
    evidence = []
    for path in paths:
        manifest = path.with_suffix(".manifest.json")
        source_sha = _sha256(path)
        manifest_sha = _sha256(manifest) if manifest.exists() else ""
        if not manifest.exists():
            raise ResearchInputPreflightError(f"Missing raw partition manifest: {manifest}")
        manifest_document = json.loads(manifest.read_text(encoding="utf-8"))
        target_sha = str(manifest_document.get("target_sha256") or "")
        if target_sha != source_sha:
            raise ResearchInputPreflightError(
                f"Raw partition SHA-256 does not match manifest: {path}"
            )
        evidence.append({
            "path": str(path),
            "sha256": source_sha,
            "manifest_path": str(manifest),
            "manifest_sha256": manifest_sha,
            "manifest_target_sha256": target_sha,
            "manifest_present": True,
        })
    return evidence


def build_eq_research_inputs(
    status_path: Path,
    actions_path: Path,
    resolutions_path: Path,
    data_dir: Path,
    output_dir: Path,
    start: date,
    end: date,
    expected_session_dates: list[date] | None = None,
    overwrite: bool = False,
) -> ResearchInputBuildResult:
    """Build a strict, point-in-time EQ all-series NSE research panel."""
    if start > end:
        raise ValueError("start must be on or before end")
    panel_path = output_dir / "eq_research_panel.parquet"
    summary_path = output_dir / "summary.json"
    if (panel_path.exists() or summary_path.exists()) and not overwrite:
        raise FileExistsError(
            f"Research input output exists in {output_dir}; "
            "rerun with overwrite explicitly"
        )

    market_dates = _market_dates(data_dir)
    decision_dates = [day for day in market_dates if start <= day <= end]
    expected = sorted(
        set(expected_session_dates or [])
    )
    missing_partitions = [
        day.isoformat()
        for day in expected
        if start <= day <= end and not _partition_path(data_dir, day).is_file()
    ]
    if missing_partitions:
        raise ResearchInputPreflightError(
            "Missing required NSE CM date partitions: " + ", ".join(missing_partitions)
        )
    if not decision_dates:
        raise ResearchInputPreflightError(
            "No locally observed NSE CM sessions in requested decision range"
        )
    if not any(candidate > decision_dates[-1] for candidate in market_dates):
        raise ResearchInputPreflightError(
            f"No next-session partition after final decision date {decision_dates[-1]}"
        )

    status_dates = _read_status_dates(status_path, start, end)
    missing_status = sorted(set(decision_dates) - status_dates)
    if missing_status:
        raise ResearchInputPreflightError(
            "Missing exact point-in-time MII evidence for decision dates: "
            + ", ".join(day.isoformat() for day in missing_status)
        )

    actions = read_corporate_actions_csv(actions_path)
    resolutions = read_corporate_action_resolution_csv(resolutions_path)
    resolved_actions, action_counts, excluded_ids, unresolved_ids = _resolved_actions(
        actions, resolutions
    )
    universe_dir = output_dir / "point_in_time_universe"
    universe = build_point_in_time_universe(
        status_path,
        data_dir,
        start,
        end,
        universe_dir,
        UniversePolicy(series=(SERIES,)),
        overwrite=overwrite,
    )
    write_universe_summary(universe, universe_dir / "summary.json")

    required_dates = sorted({
        row["trade_date"]
        for frame in universe.rows
        for row in frame.iter_rows(named=True)
        if row["trade_date"] is not None
    } | set(decision_dates))
    panel_trade_dates = sorted({
        row["trade_date"]
        for frame in universe.rows
        for row in frame.iter_rows(named=True)
        if row["trade_date"] is not None
    })
    panel_start = min(panel_trade_dates)
    panel_end = max(panel_trade_dates)
    action_dates = {
        item.action.ex_date
        for item in resolved_actions
        if panel_start < item.action.ex_date <= panel_end
    }
    required_dates = sorted(set(required_dates) | action_dates)
    available_partition_dates = [
        day for day in required_dates if _partition_path(data_dir, day).is_file()
    ]
    partition_paths = [
        _partition_path(data_dir, day) for day in available_partition_dates
    ]
    raw = _read_raw_partitions(partition_paths)
    _assert_unique_market_identities(raw)
    panel, panel_exclusions = _eligible_market_rows(universe.rows, raw)
    resolved_actions, action_evidence = _validate_action_market_evidence(
        resolved_actions,
        raw,
        panel_start,
        panel_end,
        action_counts,
        excluded_ids,
    )
    adjusted = _apply_actions(panel, resolved_actions)
    _assert_unique_market_identities(adjusted)
    adjustment_errors = (
        [
            float(
                adjusted.select(
                    (pl.col(adjusted_column) - pl.col(raw_column)
                     * pl.col("adjustment_factor")).abs().max()
                ).item() or 0.0
            )
            for raw_column, adjusted_column in zip(
                RAW_PRICE_COLUMNS, ADJUSTED_PRICE_COLUMNS, strict=True
            )
        ]
        if adjusted.height
        else [0.0]
    )
    if max(adjustment_errors) > 1e-12:
        raise ResearchInputPreflightError(
            "Adjusted OHLC failed factor recomputation validation"
        )

    sources = _source_evidence(partition_paths)
    output_dir.mkdir(parents=True, exist_ok=True)
    temporary = panel_path.with_suffix(".parquet.tmp")
    adjusted.write_parquet(temporary, compression="zstd")
    os.replace(temporary, panel_path)
    applied_ids = sorted({
        action_id
        for joined in adjusted["applied_action_ids"].to_list()
        for action_id in (joined.split(";") if joined else [])
    })
    missing_action_resolutions = sorted({
        action.event_id
        for action in actions
        if action.event_id not in {item.event_id for item in resolutions}
    })
    summary = {
        "schema_version": SCHEMA_VERSION,
        "provider": PROVIDER,
        "series": [SERIES],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "timing": "after-close decision to exact next observed session",
        "rows": adjusted.height,
        "unique_dates": adjusted["date"].n_unique() if adjusted.height else 0,
        "unique_securities": adjusted["isin"].n_unique() if adjusted.height else 0,
        "one_row_per_date_isin_series": (
            adjusted.is_empty()
            or not adjusted.select(
                pl.struct(["date", "isin", "series"]).is_duplicated().any()
            ).item()
        ),
        "decision_dates": [day.isoformat() for day in decision_dates],
        "required_partition_dates": [day.isoformat() for day in required_dates],
        "action_evidence_partition_dates": [
            day.isoformat() for day in sorted(action_dates)
        ],
        "missing_action_evidence_partition_dates": [
            day.isoformat()
            for day in sorted(action_dates - set(available_partition_dates))
        ],
        "missing_required_date_partitions": [],
        "missing_exact_mii_decision_dates": [],
        "status_input": str(status_path),
        "status_input_sha256": _sha256(status_path),
        "actions_input": str(actions_path),
        "actions_input_sha256": _sha256(actions_path),
        "resolutions_input": str(resolutions_path),
        "resolutions_input_sha256": _sha256(resolutions_path),
        "source_partitions": sources,
        "source_partitions_sha256": hashlib.sha256(
            "".join(
                f"{item['path']}:{item['sha256']}:{item['manifest_sha256']}\n"
                for item in sources
            ).encode()
        ).hexdigest(),
        "output_path": str(panel_path),
        "output_sha256": _sha256(panel_path),
        "point_in_time_universe_sha256": _sha256(
            universe_dir / "summary.json"
        ),
        "point_in_time_universe": {
            "membership_status_counts": universe.summary["membership_status_counts"],
            "tradability_status_counts": universe.summary["tradability_status_counts"],
            "rows": universe.summary["rows"],
        },
        "panel_exclusion_counts": panel_exclusions,
        "action_counts": action_counts,
        "resolved_split_bonus_action_count": len(resolved_actions),
        "resolved_split_bonus_action_ids": sorted(
            item.action.event_id for item in resolved_actions
        ),
        "resolved_action_market_evidence": action_evidence,
        "applied_action_ids": applied_ids,
        "excluded_action_ids": sorted(set(excluded_ids)),
        "unresolved_action_ids": unresolved_ids,
        "missing_action_resolution_ids": missing_action_resolutions,
        "conflict_counts": {
            "universe_membership": universe.summary["membership_status_counts"].get(
                "conflict", 0
            ),
            "corporate_action_resolution": action_counts["conflicting_resolutions"],
        },
        "adjustment_evidence": {
            "validated_ohlc_cells": adjusted.height * len(RAW_PRICE_COLUMNS),
            "max_absolute_recomputation_error": max(adjustment_errors),
            "valid": max(adjustment_errors) <= 1e-12,
        },
        "policy": {
            "provider_mixing": False,
            "series": SERIES,
            "exact_isin_series_required": True,
            "exact_instrument_and_symbol_join_required": True,
            "isin_series_symbol_bridging": False,
            "nearest_date_fallback": False,
            "raw_data_modified": False,
            "adjustment_types": ["split", "bonus"],
            "adjustment_math": "build_price_adjustment_factors",
            "expected_session_dates_required": bool(expected_session_dates is not None),
            "exact_mii_decision_coverage_required": True,
        },
    }
    temporary_summary = summary_path.with_suffix(".json.tmp")
    temporary_summary.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary_summary, summary_path)
    return ResearchInputBuildResult(
        adjusted, panel_path, universe_dir, summary
    )
