"""Build date-stamped investable-universe evidence without inferred intervals."""

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

SCHEMA_VERSION = 1
TIMING_AFTER_CLOSE = "after-close-to-next-session"
DEFAULT_SERIES = ("EQ", "SM")
MEMBERSHIP_FIELDS = [
    "decision_date",
    "trade_date",
    "exchange",
    "segment",
    "canonical_identity",
    "isin",
    "symbol_at_decision",
    "observed_symbols",
    "series",
    "exchange_instrument_id",
    "membership_status",
    "eligibility_reason",
    "identity_source",
    "status_observation_date",
    "source_url",
    "market_data_available",
    "market_observation_date",
    "market_close",
    "market_volume",
    "market_turnover",
    "market_trades",
    "market_row_count",
    "tradability_status",
    "tradability_reason",
    "liquidity_lookback_sessions",
    "liquidity_market_rows",
    "liquidity_observed_dates",
    "average_volume",
    "average_turnover",
    "as_of_timing",
    "series_policy",
    "status_evidence_complete",
]


@dataclass(frozen=True, slots=True)
class UniversePolicy:
    """Explicit PIT universe and optional tradability policy."""

    series: tuple[str, ...] = DEFAULT_SERIES
    timing: str = TIMING_AFTER_CLOSE
    liquidity_lookback_sessions: int = 20
    min_price: float | None = None
    min_average_volume: float | None = None
    min_average_turnover: float | None = None
    min_observations: int | None = None

    def __post_init__(self) -> None:
        series = tuple(dict.fromkeys(value.strip().upper() for value in self.series if value.strip()))
        if not series:
            raise ValueError("Universe series policy must contain at least one series")
        if self.timing != TIMING_AFTER_CLOSE:
            raise ValueError(f"Unsupported as-of timing: {self.timing}")
        if self.liquidity_lookback_sessions <= 0:
            raise ValueError("Liquidity lookback sessions must be positive")
        thresholds = (
            self.min_price,
            self.min_average_volume,
            self.min_average_turnover,
            self.min_observations,
        )
        if any(value is not None and value < 0 for value in thresholds):
            raise ValueError("Universe thresholds must be non-negative")
        object.__setattr__(self, "series", series)


@dataclass(frozen=True, slots=True)
class UniverseBuildResult:
    rows: list[pl.DataFrame]
    output_paths: list[Path]
    summary: dict[str, object]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _canonical_identity(isin: str | None, series: str, symbol: str = "") -> str:
    if isin:
        return f"{isin}|{series}"
    return f"{series}|{symbol}"


def _eligible_market_dates(market_root: Path) -> list[date]:
    paths = sorted(
        (market_root / "interval=1d").glob("year=*/date=*.parquet")
    )
    return sorted(
        date.fromisoformat(path.stem.removeprefix("date=")) for path in paths
    )


def _market_files_for_dates(
    market_root: Path, dates: set[date]
) -> list[Path]:
    return [
        market_root
        / "interval=1d"
        / f"year={day.year}"
        / f"date={day.isoformat()}.parquet"
        for day in sorted(dates)
    ]


def _read_status_rows(
    status_path: Path, start: date, end: date, series: tuple[str, ...]
) -> pl.DataFrame:
    schema_overrides = {
        "observation_date": pl.Date,
        "normal_market_status": pl.String,
        "normal_market_eligibility": pl.String,
        "deletion_flag": pl.String,
        "exchange_instrument_id": pl.String,
        "isin": pl.String,
    }
    return (
        pl.scan_csv(
            status_path,
            try_parse_dates=True,
            schema_overrides=schema_overrides,
        )
        .select(
            "observation_date", "exchange", "segment", "symbol", "series", "isin",
            "exchange_instrument_id", "instrument_name", "normal_market_status",
            "normal_market_eligibility", "deletion_flag", "source", "source_url",
        )
        .filter(
            (pl.col("observation_date") >= start)
            & (pl.col("observation_date") <= end)
            & pl.col("series").is_in(series)
        )
        .collect()
    )


def _read_market_rows(
    market_root: Path, dates: set[date], series: tuple[str, ...]
) -> pl.DataFrame:
    files = _market_files_for_dates(market_root, dates)
    files = [path for path in files if path.exists()]
    if not files:
        return pl.DataFrame(schema={
            "date": pl.Date,
            "symbol": pl.String,
            "series": pl.String,
            "isin": pl.String,
            "exchange_instrument_id": pl.String,
            "session_id": pl.String,
            "source_row_number": pl.Int64,
            "open": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Int64,
            "turnover": pl.Float64,
            "trades": pl.Int64,
        })
    schema = {
        "date": pl.Date,
        "symbol": pl.String,
        "series": pl.String,
        "isin": pl.String,
        "exchange_instrument_id": pl.String,
        "session_id": pl.String,
        "source_row_number": pl.Int64,
        "open": pl.Float64,
        "close": pl.Float64,
        "volume": pl.Int64,
        "turnover": pl.Float64,
        "trades": pl.Int64,
    }
    return (
        pl.scan_parquet(
            [str(path) for path in files],
            hive_partitioning=False,
            schema=schema,
            extra_columns="ignore",
            cast_options=pl.ScanCastOptions(integer_cast="allow-float"),
        )
        .select(list(schema))
        .filter(pl.col("series").is_in(series))
        .collect()
    )


def _row_membership(row: dict[str, object]) -> tuple[str, str]:
    status = str(row.get("normal_market_status") or "")
    eligible = str(row.get("normal_market_eligibility") or "")
    deleted = str(row.get("deletion_flag") or "").upper()
    if not status or not eligible or not deleted:
        return "unknown", "missing_mii_status_fields"
    if deleted == "Y":
        return "ineligible", "mii_deletion_flag"
    if deleted != "N":
        return "conflict", f"unexpected_deletion_flag={deleted}"
    if eligible == "0":
        return "ineligible", (
            "mii_suspended"
            if status == "3"
            else "mii_not_allowed_to_trade"
        )
    if eligible == "1" and status == "3":
        return "conflict", "mii_suspended_but_eligible"
    if eligible == "1" and status in {"1", "2", "4", "5", "6"}:
        return "eligible", "mii_eligible_for_normal_market"
    return "conflict", f"unexpected_mii_status={status}/{eligible}"


def _status_membership(
    status_rows: pl.DataFrame, decision_date: date
) -> pl.DataFrame:
    if status_rows.is_empty():
        return pl.DataFrame(schema={
            "decision_date": pl.Date,
            "exchange": pl.String,
            "segment": pl.String,
            "canonical_identity": pl.String,
            "isin": pl.String,
            "symbol_at_decision": pl.String,
            "observed_symbols": pl.String,
            "series": pl.String,
            "exchange_instrument_id": pl.String,
            "membership_status": pl.String,
            "eligibility_reason": pl.String,
            "identity_source": pl.String,
            "status_observation_date": pl.Date,
            "source_url": pl.String,
        })
    classified = []
    for row in status_rows.iter_rows(named=True):
        membership, reason = _row_membership(row)
        classified.append({
            **row,
            "membership_status": membership,
            "eligibility_reason": reason,
            "decision_date": decision_date,
            "canonical_identity": _canonical_identity(
                row["isin"], row["series"], row["symbol"]
            ),
            "exchange": row.get("exchange"),
            "segment": row.get("segment"),
        })
    classified_frame = pl.DataFrame(classified)
    results = []
    for key, group in classified_frame.group_by(
        ["canonical_identity", "isin", "series"], maintain_order=True
    ):
        del key
        eligible = group.filter(pl.col("membership_status") == "eligible")
        conflict = group.filter(pl.col("membership_status") == "conflict")
        if eligible.height > 0:
            candidates = eligible
            status = "eligible"
            reason = "mii_eligible_for_normal_market"
            if candidates.select(
                pl.struct(["symbol", "exchange_instrument_id"])
            ).n_unique() > 1:
                status = "conflict"
                reason = "multiple_eligible_exchange_identities"
        elif conflict.height > 0:
            candidates = conflict
            status = "conflict"
            reason = "|".join(sorted(set(conflict["eligibility_reason"].to_list())))
        else:
            candidates = group
            statuses = set(group["membership_status"].to_list())
            status = (
                "unknown"
                if "unknown" in statuses
                else "ineligible"
            )
            reason = "|".join(sorted(set(group["eligibility_reason"].to_list())))
        candidate_identities = candidates.select(
            "symbol", "exchange_instrument_id", "instrument_name"
        ).unique().sort("symbol", "exchange_instrument_id")
        selected = candidate_identities.row(0, named=True) if candidate_identities.height == 1 else {
            "symbol": "",
            "exchange_instrument_id": "",
            "instrument_name": "",
        }
        results.append({
            "decision_date": decision_date,
            "exchange": "NSE",
            "segment": "CM",
            "canonical_identity": group["canonical_identity"][0],
            "isin": group["isin"][0],
            "symbol_at_decision": selected["symbol"],
            "observed_symbols": "|".join(
                sorted(set(group["symbol"].drop_nulls().to_list()))
            ),
            "series": group["series"][0],
            "exchange_instrument_id": selected["exchange_instrument_id"],
            "membership_status": status,
            "eligibility_reason": reason,
            "identity_source": "NSE CM MII Security File",
            "status_observation_date": decision_date,
            "source_url": "|".join(
                sorted(set(group["source_url"].drop_nulls().to_list()))
            ),
        })
    return pl.DataFrame(results).sort(
        ["membership_status", "series", "symbol_at_decision", "isin"]
    )


def _unknown_market_membership(
    market_rows: pl.DataFrame, decision_date: date
) -> pl.DataFrame:
    grouped = market_rows.filter(pl.col("date") == decision_date).group_by(
        ["isin", "series"], maintain_order=True
    ).agg(
        pl.col("symbol").drop_nulls().unique().sort().alias("symbols"),
        pl.col("exchange_instrument_id").drop_nulls().unique().sort().alias("ids"),
    )
    rows = []
    for row in grouped.sort(["series", "isin"]).iter_rows(named=True):
        symbols = row["symbols"]
        ids = row["ids"]
        conflict = len(symbols) > 1 or len(ids) > 1
        rows.append({
            "decision_date": decision_date,
            "exchange": "NSE",
            "segment": "CM",
            "canonical_identity": _canonical_identity(
                row["isin"], row["series"], symbols[0] if len(symbols) == 1 else ""
            ),
            "isin": row["isin"],
            "symbol_at_decision": symbols[0] if len(symbols) == 1 else "",
            "observed_symbols": "|".join(symbols),
            "series": row["series"],
            "exchange_instrument_id": ids[0] if len(ids) == 1 else "",
            "membership_status": "conflict" if conflict else "unknown",
            "eligibility_reason": (
                "market_identity_maps_to_multiple_symbols_or_instruments"
                if conflict else "no_exact_mii_snapshot"
            ),
            "identity_source": "nse_cm_all_series market observation",
            "status_observation_date": None,
            "source_url": "data/raw/provider=nse_cm_all_series",
        })
    return pl.DataFrame(rows, schema_overrides={"decision_date": pl.Date})


def _market_evidence_for_membership(
    members: pl.DataFrame,
    market_rows: pl.DataFrame,
    decision_date: date,
    trade_date: date,
    lookback_dates: list[date],
    policy: UniversePolicy,
) -> pl.DataFrame:
    lookback_set = set(lookback_dates)
    decision_market = market_rows.filter(pl.col("date") == decision_date)
    lookback_market = market_rows.filter(pl.col("date").is_in(list(lookback_set)))
    enriched = []
    for member in members.iter_rows(named=True):
        identity = pl.lit(True)
        if member.get("exchange_instrument_id"):
            identity = (
                identity
                & (pl.col("exchange_instrument_id") == member["exchange_instrument_id"])
                & (pl.col("series") == member["series"])
            )
        elif member.get("isin"):
            identity = (
                (pl.col("isin") == member["isin"])
                & (pl.col("series") == member["series"])
            )
        else:
            identity = (
                (pl.col("symbol") == member["symbol_at_decision"])
                & (pl.col("series") == member["series"])
            )
        day_rows = decision_market.filter(identity).sort(
            ["session_id", "source_row_number"]
        )
        market_available = day_rows.height > 0
        market_row_count = day_rows.height
        final_row = day_rows.tail(1).row(0, named=True) if market_available else None
        lookback = lookback_market.filter(identity)
        lookback_rows = lookback.height
        lookback_observation_dates = (
            int(lookback["date"].n_unique()) if lookback_rows else 0
        )
        daily_liquidity = (
            lookback.group_by("date").agg(
                pl.col("volume").sum().alias("volume"),
                pl.col("turnover").sum().alias("turnover"),
            )
            if lookback_rows
            else pl.DataFrame()
        )
        average_volume = (
            float(daily_liquidity["volume"].mean())
            if not daily_liquidity.is_empty()
            else None
        )
        average_turnover = (
            float(daily_liquidity["turnover"].mean())
            if not daily_liquidity.is_empty()
            else None
        )
        filters_enabled = any(value is not None for value in (
            policy.min_price,
            policy.min_average_volume,
            policy.min_average_turnover,
            policy.min_observations,
        ))
        if member["membership_status"] != "eligible":
            tradability_status = "not_evaluated"
            tradability_reason = "base_membership_not_eligible"
        elif not filters_enabled:
            tradability_status = "eligible_without_filters"
            tradability_reason = "optional_filters_not_configured"
        elif not market_available:
            tradability_status = "unknown"
            tradability_reason = "decision_date_market_row_missing"
        else:
            failures = []
            close = final_row.get("close") if final_row else None
            if policy.min_price is not None and (
                close is None or close < policy.min_price
            ):
                failures.append("min_price")
            if policy.min_average_volume is not None and (
                average_volume is None or average_volume < policy.min_average_volume
            ):
                failures.append("min_average_volume")
            if policy.min_average_turnover is not None and (
                average_turnover is None
                or average_turnover < policy.min_average_turnover
            ):
                failures.append("min_average_turnover")
            if policy.min_observations is not None and (
                lookback_observation_dates < policy.min_observations
            ):
                failures.append("min_observations")
            tradability_status = "tradable" if not failures else "not_tradable"
            tradability_reason = "passes_all_filters" if not failures else "|".join(failures)
        enriched.append({
            **member,
            "trade_date": trade_date,
            "market_data_available": market_available,
            "market_observation_date": decision_date if market_available else None,
            "market_row_count": market_row_count,
            "market_close": final_row.get("close") if final_row else None,
            "market_volume": (
                int(day_rows["volume"].sum()) if market_available else None
            ),
            "market_turnover": (
                float(day_rows["turnover"].sum()) if market_available else None
            ),
            "market_trades": (
                int(day_rows["trades"].sum()) if market_available else None
            ),
            "tradability_status": tradability_status,
            "tradability_reason": tradability_reason,
            "liquidity_lookback_sessions": len(lookback_dates),
            "liquidity_market_rows": lookback_rows,
            "liquidity_observed_dates": lookback_observation_dates,
            "average_volume": average_volume,
            "average_turnover": average_turnover,
            "as_of_timing": policy.timing,
            "series_policy": ",".join(policy.series),
            "status_evidence_complete": member["membership_status"] != "unknown",
        })
    return pl.DataFrame(
        enriched, schema_overrides={
            "decision_date": pl.Date,
            "trade_date": pl.Date,
            "status_observation_date": pl.Date,
            "market_observation_date": pl.Date,
        }
    ).select(
        *MEMBERSHIP_FIELDS
    ) if enriched else pl.DataFrame(schema={
        name: (
            pl.Date
            if name in {"decision_date", "trade_date", "status_observation_date", "market_observation_date"}
            else pl.Boolean
            if name in {"market_data_available", "status_evidence_complete"}
            else pl.Int64
            if name in {
                "market_volume", "market_trades", "market_row_count",
                "liquidity_lookback_sessions", "liquidity_market_rows",
                "liquidity_observed_dates",
            }
            else pl.Float64
            if name in {"market_close", "market_turnover", "average_volume", "average_turnover"}
            else pl.String
        )
        for name in MEMBERSHIP_FIELDS
    })


def _write_daily_frame(
    frame: pl.DataFrame, output_dir: Path, decision_date: date, overwrite: bool
) -> tuple[Path, bool]:
    output = (
        output_dir
        / f"year={decision_date.year}"
        / f"decision_date={decision_date.isoformat()}.parquet"
    )
    if output.exists() and not overwrite:
        raise FileExistsError(
            f"Universe output exists: {output}; rerun with overwrite explicitly"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".parquet.tmp")
    frame.sort(
        ["membership_status", "series", "canonical_identity"]
    ).write_parquet(temporary, compression="zstd")
    os.replace(temporary, output)
    return output, True


def build_point_in_time_universe(
    status_path: Path,
    market_root: Path,
    start: date,
    end: date,
    output_dir: Path,
    policy: UniversePolicy,
    overwrite: bool = False,
) -> UniverseBuildResult:
    """Build exact-date membership and separate tradability evidence."""
    if start > end:
        raise ValueError("start must be on or before end")
    if (output_dir / "summary.json").exists() and not overwrite:
        raise FileExistsError(
            f"Universe output exists: {output_dir / 'summary.json'}; "
            "rerun with overwrite explicitly"
        )
    provider_root = market_root / "provider=nse_cm_all_series"
    market_dates = _eligible_market_dates(provider_root)
    decision_dates = [day for day in market_dates if start <= day <= end]
    if not decision_dates:
        raise ValueError("No locally observed NSE CM sessions in requested range")

    status_rows = _read_status_rows(status_path, min(decision_dates), end, policy.series)
    status_dates = set(status_rows["observation_date"].unique().to_list())
    needed_dates: set[date] = set()
    trade_dates: dict[date, date | None] = {}
    lookback_dates: dict[date, list[date]] = {}
    for day in decision_dates:
        later = [candidate for candidate in market_dates if candidate > day]
        trade_dates[day] = later[0] if later else None
        prior_or_same = [candidate for candidate in market_dates if candidate <= day]
        selected = prior_or_same[-policy.liquidity_lookback_sessions:]
        lookback_dates[day] = selected
        needed_dates.update(selected)

    market_rows = _read_market_rows(provider_root, needed_dates, policy.series)
    frames: list[pl.DataFrame] = []
    paths: list[Path] = []
    for day in decision_dates:
        if trade_dates[day] is None:
            continue
        exact_status = status_rows.filter(pl.col("observation_date") == day)
        status_complete = day in status_dates
        members = (
            _status_membership(exact_status, day)
            if status_complete
            else _unknown_market_membership(market_rows, day)
        )
        enriched = _market_evidence_for_membership(
            members,
            market_rows,
            day,
            trade_dates[day],
            lookback_dates[day],
            policy,
        )
        path, _ = _write_daily_frame(enriched, output_dir, day, overwrite)
        frames.append(enriched)
        paths.append(path)

    all_rows = (
        pl.concat(frames, how="vertical_relaxed")
        if frames
        else _market_evidence_for_membership(
            _status_membership(pl.DataFrame(), start),
            market_rows,
            start,
            start,
            [],
            policy,
        )
    )
    membership_counts = {
        row["membership_status"]: row["len"]
        for row in all_rows.group_by("membership_status").len().to_dicts()
    }
    tradability_counts = {
        row["tradability_status"]: row["len"]
        for row in all_rows.group_by("tradability_status").len().to_dicts()
    }
    market_fingerprint = hashlib.sha256()
    for path in _market_files_for_dates(provider_root, needed_dates):
        if path.exists():
            manifest = path.with_suffix(".manifest.json")
            value = (
                json.loads(manifest.read_text(encoding="utf-8")).get("target_sha256", "")
                if manifest.exists()
                else _sha256(path)
            )
            market_fingerprint.update(f"{path.as_posix()}:{value}\n".encode())
    summary = {
        "schema_version": SCHEMA_VERSION,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "timing": policy.timing,
        "series_policy": list(policy.series),
        "status_input": str(status_path),
        "status_input_sha256": _sha256(status_path),
        "market_provider": "nse_cm_all_series",
        "market_manifest_fingerprint": market_fingerprint.hexdigest(),
        "decision_dates_requested": [day.isoformat() for day in decision_dates],
        "decision_dates_written": len(frames),
        "decision_dates_without_next_session": sum(
            trade_dates[day] is None for day in decision_dates
        ),
        "exact_status_decision_dates": len(status_dates & set(decision_dates)),
        "missing_status_decision_dates": len(set(decision_dates) - status_dates),
        "rows": all_rows.height,
        "membership_status_counts": dict(sorted(membership_counts.items())),
        "tradability_status_counts": dict(sorted(tradability_counts.items())),
        "output_paths": [str(path) for path in paths],
        "policy": {
            "series": list(policy.series),
            "exact_mii_snapshot_required_for_eligible": True,
            "unknown_is_not_eligible": True,
            "market_presence_required_for_membership": False,
            "liquidity_lookback_sessions": policy.liquidity_lookback_sessions,
            "min_price": policy.min_price,
            "min_average_volume": policy.min_average_volume,
            "min_average_turnover": policy.min_average_turnover,
            "min_observations": policy.min_observations,
        },
    }
    return UniverseBuildResult(frames, paths, summary)


def write_universe_summary(result: UniverseBuildResult, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(result.summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, output)
