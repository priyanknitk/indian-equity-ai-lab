"""Normalize locally saved NSE equity action responses for the historical cadence study."""

import argparse
import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import polars as pl

from indian_equity_ai.ingestion.nse_corporate_actions import (
    _parse_date,
    _parse_purpose,
    write_canonical_corporate_actions_csv,
)
from indian_equity_ai.reference.corporate_action_gap_audit import (
    read_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    resolve_corporate_action_identities,
    write_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_actions import (
    CorporateAction,
    read_corporate_actions_csv,
)
from indian_equity_ai.reference.security_identity import (
    read_identity_observations_csv,
    read_symbol_transitions_csv,
)

INPUT_DIR = Path("data/experiments/exp_002_historical_inputs")
NSE_ACTIONS = "https://www.nseindia.com/api/corporates-corporateActions?index=equities"
EXPORTS = (("05-02-2024", "31-12-2024"), ("01-01-2025", "14-12-2025"))
LAST_EXPORT_DATE = date(2025, 12, 14)


def normalize_predecessor_isins(
    actions: list[CorporateAction], root: Path
) -> list[CorporateAction]:
    paths = {date.fromisoformat(path.stem[5:]): path for path in root.glob("year=*/date=*.parquet")}
    ordered = sorted(paths)
    prior = dict(zip(ordered[1:], ordered[:-1], strict=True))
    rows = {}

    def exact(day: date, symbol: str) -> tuple[str, str] | None:
        if day not in rows:
            frame = pl.read_parquet(
                paths[day], columns=["symbol", "series", "isin", "exchange_instrument_id"]
            ).filter(pl.col("series") == "EQ")
            grouped = (
                frame.group_by("symbol")
                .agg(pl.len().alias("count"), pl.col("isin", "exchange_instrument_id").first())
                .filter(pl.col("count") == 1)
            )
            rows[day] = {
                s: (i, n)
                for s, i, n in grouped.select(
                    "symbol", "isin", "exchange_instrument_id"
                ).iter_rows()
                if i and n
            }
        return rows[day].get(symbol)

    result = []
    for action in actions:
        if (
            action.action_type not in {"split", "bonus"}
            or action.series != "EQ"
            or not action.isin
            or action.ex_date not in prior
        ):
            result.append(action)
            continue
        before = exact(prior[action.ex_date], action.symbol)
        event = exact(action.ex_date, action.symbol)
        if before and event and before == (action.isin, event[1]) and before[0] != event[0]:
            # The filing identifies predecessor shares; the ex-date identity is resolved anew.
            action = replace(action, isin=None, event_id="")
        result.append(action)
    return result


def prepare(directory: Path) -> None:
    reference = Path("data/reference")
    current = read_corporate_actions_csv(reference / "corporate_actions.csv")
    current_resolutions = read_corporate_action_resolution_csv(
        Path("data/corporate_action_identity_audit/resolutions.csv")
    )
    historical = {}
    for first, last in EXPORTS:
        path = directory / f"actions-{first}-{last}.json"
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"Missing NSE action rows in {path}")
        for row in rows:
            ex_date = _parse_date(row["exDate"])
            if ex_date is None:
                raise ValueError(f"NSE action without ex-date in {path}")
            action_type, ratio, cash = _parse_purpose(row["subject"])
            action = CorporateAction(
                symbol=row["symbol"],
                series=row["series"],
                isin=row["isin"] or None,
                action_type=action_type,
                ex_date=ex_date,
                shares_per_old_share=ratio,
                cash_amount=cash,
                purpose=row["subject"],
                source="NSE equity actions response",
                source_url=f"{NSE_ACTIONS}&from_date={first}&to_date={last}",
                retrieved_on=date(2026, 12, 14),
            )
            historical[action.event_id] = action
    historical = {
        action.event_id: action
        for action in normalize_predecessor_isins(
            list(historical.values()), Path("data/raw/provider=nse_cm_all_series/interval=1d")
        )
    }
    transitions = read_symbol_transitions_csv(reference / "symbol_transitions.csv")
    adjusted = [
        action for action in historical.values() if action.action_type in {"split", "bonus"}
    ]
    days = sorted({str(action.ex_date) for action in adjusted})
    symbols = sorted(
        {action.symbol for action in adjusted} | {item.new_symbol for item in transitions}
    )
    observations = directory / "identity_subset.csv"
    pl.concat(
        [
            pl.scan_csv(reference / filename, infer_schema=False).filter(
                pl.col("observation_date").is_in(days) & pl.col("symbol").is_in(symbols)
            )
            for filename in (
                "nse_mii_identity_observations.csv",
                "market_identity_observations.csv",
            )
        ]
    ).sink_csv(observations)
    historical_resolutions = resolve_corporate_action_identities(
        adjusted, read_identity_observations_csv(observations), transitions
    )
    write_canonical_corporate_actions_csv(
        [
            *historical.values(),
            *(action for action in current if action.ex_date > LAST_EXPORT_DATE),
        ],
        directory / "corporate_actions.csv",
    )
    write_corporate_action_resolution_csv(
        [*historical_resolutions, *current_resolutions], directory / "resolutions.csv"
    )
    print(
        f"{len(historical)} historical actions; {len(adjusted)} split/bonus resolutions attempted"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=INPUT_DIR)
    prepare(parser.parse_args().directory)
