"""Resolve sell-only exits from verified NSE series changes."""

import math
from datetime import date
from itertools import pairwise
from pathlib import Path

import polars as pl

from indian_equity_ai.reference.corporate_actions import read_corporate_actions_csv
from indian_equity_ai.reference.point_in_time_universe import classify_mii_membership
from indian_equity_ai.research.momentum_volume import (
    Bar,
    ExperimentError,
    Identity,
    Period,
    Protocol,
    SuccessorExit,
)


def load_successor_exits(
    periods: list[Period],
    bars: dict[date, dict[Identity, Bar]],
    protocol: Protocol,
    data_dir: Path,
    status_path: Path,
    actions_path: Path,
    *,
    unresolved: dict[tuple[date, Identity], str] | None = None,
) -> dict[tuple[date, Identity], SuccessorExit]:
    if protocol.exit_policy == "strict_eq_only":
        return {}
    missing = set()
    for period in periods:
        for ranking in period.rankings.values():
            for signal in ranking[: protocol.positions]:
                identity = signal.identity
                if identity not in bars[period.dates[0]]:
                    continue
                for as_of, day in pairwise(period.dates):
                    if identity not in bars[day]:
                        missing.add((as_of, day, identity, period.members[identity]))
                        break
    return verify_successor_exits(
        missing, bars, data_dir, status_path, actions_path, unresolved=unresolved
    )


def verify_successor_exits(
    missing: set[tuple[date, date, Identity, str]],
    bars: dict[date, dict[Identity, Bar]],
    data_dir: Path,
    status_path: Path,
    actions_path: Path,
    *,
    unresolved: dict[tuple[date, Identity], str] | None = None,
) -> dict[tuple[date, Identity], SuccessorExit]:
    if not missing:
        return {}
    status = (
        pl.scan_csv(status_path, infer_schema=False)
        .select(
            "observation_date",
            "isin",
            "series",
            "symbol",
            "exchange_instrument_id",
            "normal_market_status",
            "normal_market_eligibility",
            "deletion_flag",
        )
        .filter(
            pl.col("observation_date").is_in(sorted({str(row[0]) for row in missing}))
            & pl.col("isin").is_in(sorted({row[2][0] for row in missing}))
        )
        .collect()
    )
    actions = read_corporate_actions_csv(actions_path)
    exits = {}
    partitions = {}

    def reject(key: tuple[date, Identity], reason: str) -> None:
        if unresolved is None:
            raise ExperimentError(reason)
        unresolved[key] = reason

    for as_of, day, identity, symbol in sorted(missing):
        key = (day, identity)
        isin, instrument, series = identity
        rows = status.filter(
            (pl.col("observation_date") == str(as_of)) & (pl.col("isin") == isin)
        ).to_dicts()
        old = [
            row
            for row in rows
            if (row["series"], row["symbol"], row["exchange_instrument_id"])
            == (series, symbol, instrument)
        ]
        eligible = [row for row in rows if classify_mii_membership(row)[0] == "eligible"]
        if (
            len(old) != 1
            or classify_mii_membership(old[0])[0] != "ineligible"
            or len(eligible) != 1
            or eligible[0]["series"] != "BE"
            or eligible[0]["symbol"] != symbol
            or not eligible[0]["exchange_instrument_id"]
            or any(classify_mii_membership(row)[0] == "conflict" for row in rows)
        ):
            reject(key, f"No verified EQ-to-BE exit for {identity} on {day}")
            continue
        new_id = eligible[0]["exchange_instrument_id"]
        if any(
            action.ex_date == day
            and (action.symbol == symbol or action.isin == isin)
            and action.action_type in {"split", "bonus"}
            for action in actions
        ):
            reject(key, f"Coincident split/bonus blocks successor exit for {identity}")
            continue
        if day not in partitions:
            path = (
                data_dir
                / "provider=nse_cm_all_series"
                / "interval=1d"
                / f"year={day.year}"
                / f"date={day}.parquet"
            )
            partitions[day] = pl.read_parquet(
                path,
                columns=[
                    "date",
                    "isin",
                    "series",
                    "symbol",
                    "exchange_instrument_id",
                    "open",
                    "volume",
                    "source_row_sha256",
                ],
            )
        observed = partitions[day].filter(
            (pl.col("date") == day)
            & (pl.col("isin") == isin)
            & (pl.col("series") == "BE")
            & (pl.col("symbol") == symbol)
            & (pl.col("exchange_instrument_id") == new_id)
        )
        if observed.height != 1:
            reject(key, f"Missing or ambiguous verified successor open for {isin} on {day}")
            continue
        opening, volume, source_hash = observed.select("open", "volume", "source_row_sha256").row(0)
        if (
            opening is None
            or not math.isfinite(opening)
            or opening <= 0
            or not volume
            or volume < 0
        ):
            reject(key, f"Invalid verified successor open for {isin} on {day}")
            continue
        if not source_hash:
            reject(key, f"Missing verified successor source fingerprint for {isin} on {day}")
            continue
        # The ISIN and share count are unchanged; continue on the last EQ adjusted share basis.
        exits[key] = SuccessorExit(
            as_of,
            (isin, new_id, "BE"),
            symbol,
            opening,
            opening * bars[as_of][identity].factor,
            source_hash,
        )
    return exits
