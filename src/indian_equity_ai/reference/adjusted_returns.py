"""Derive split/bonus-adjusted prices and close returns from immutable bars."""

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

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

SCHEMA_VERSION = 1
RAW_PRICE_COLUMNS = ("open", "high", "low", "close")
ADJUSTED_PRICE_COLUMNS = tuple(f"adjusted_{column}" for column in RAW_PRICE_COLUMNS)


@dataclass(frozen=True, slots=True)
class AdjustedReturnBuildResult:
    outputs: list[Path]
    summary: dict[str, object]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _share_count_actions(
    symbol: str,
    series: str,
    actions: list[CorporateAction],
    resolutions: dict[str, CorporateActionIdentityResolution],
) -> list[CorporateAction]:
    matched = []
    for action in actions:
        if action.action_type not in {"split", "bonus"}:
            continue
        resolution = resolutions.get(action.event_id)
        if (
            resolution is None
            or not resolution.resolution_status.startswith("resolved_")
            or resolution.resolved_symbol.upper() != symbol.upper()
            or resolution.series.upper() != series.upper()
        ):
            continue
        matched.append(action)
    return matched


def build_adjusted_price_and_return_frame(
    bars: pl.DataFrame,
    actions: list[CorporateAction],
    as_of_date: date | None = None,
) -> pl.DataFrame:
    """Create a derived OHLC/factor/return view without mutating raw bars."""
    required = {"date", "symbol", "series", "open", "high", "low", "close", "volume"}
    missing = required - set(bars.columns)
    if missing:
        raise ValueError(f"Raw market data missing columns: {sorted(missing)}")
    if bars.is_empty():
        raise ValueError("Raw market data is empty")
    if bars.select(
        pl.struct(["date", "symbol", "series"]).is_duplicated().any()
    ).item():
        raise ValueError("Raw market data has duplicate date/symbol/series rows")
    if bars["series"].n_unique() != 1 or bars["symbol"].n_unique() != 1:
        raise ValueError("Adjusted-price input must contain one symbol and one series")

    ordered = bars.sort("date")
    dates = ordered["date"].to_list()
    cutoff = as_of_date or dates[-1]
    factors = build_price_adjustment_factors(dates, actions, as_of_date=cutoff)
    applicable = sorted(
        (
            action for action in actions
            if action.action_type in {"split", "bonus"}
            and action.ex_date <= cutoff
        ),
        key=lambda item: (item.ex_date, item.event_id),
    )
    result = ordered.with_columns(
        pl.Series(
            "adjustment_factor",
            [float(factors[day]) for day in dates],
            dtype=pl.Float64,
        ),
        pl.Series(
            "applied_action_ids",
            [
                ";".join(
                    action.event_id
                    for action in applicable
                    if day < action.ex_date
                )
                for day in dates
            ],
            dtype=pl.String,
        ),
        pl.Series(
            "as_of_date",
            [cutoff] * len(dates),
            dtype=pl.Date,
        ),
    )
    for raw_column, adjusted_column in zip(
        RAW_PRICE_COLUMNS, ADJUSTED_PRICE_COLUMNS, strict=True
    ):
        result = result.with_columns(
            (pl.col(raw_column) * pl.col("adjustment_factor")).alias(adjusted_column)
        )
    return (
        result.with_columns(
            pl.col("close").shift(1).over(["symbol", "series"]).alias("previous_close"),
            pl.col("adjusted_close")
            .shift(1)
            .over(["symbol", "series"])
            .alias("previous_adjusted_close"),
            pl.col("date").shift(1).over(["symbol", "series"]).alias("previous_bar_date"),
        )
        .with_columns(
            (pl.col("close") / pl.col("previous_close") - 1).alias("raw_close_return"),
            (
                pl.col("adjusted_close")
                / pl.col("previous_adjusted_close")
                - 1
            ).alias("adjusted_close_return"),
            (pl.col("date") - pl.col("previous_bar_date"))
            .dt.total_days()
            .alias("calendar_days_from_previous_bar"),
        )
    )


def build_provider_adjusted_returns(
    actions_path: Path,
    resolutions_path: Path,
    data_dir: Path,
    output_dir: Path,
    provider: str = "tejhq",
    symbol: str | None = None,
    series: str = "EQ",
    as_of_date: date | None = None,
    overwrite: bool = False,
) -> AdjustedReturnBuildResult:
    """Build one or all TejHQ symbol/series adjusted-price and return datasets."""
    if provider != "tejhq":
        raise ValueError(
            "The adjusted-return MVP currently supports TejHQ symbol datasets only"
        )
    actions = read_corporate_actions_csv(actions_path)
    resolutions_list = read_corporate_action_resolution_csv(resolutions_path)
    resolutions = {item.event_id: item for item in resolutions_list}
    provider_dir = data_dir / f"provider={provider}" / "interval=1d"
    if symbol:
        files = [provider_dir / f"symbol={symbol.upper()}.parquet"]
        files = [path for path in files if path.exists()]
    else:
        files = sorted(provider_dir.glob("symbol=*.parquet"))
    if not files:
        raise FileNotFoundError(f"No {provider} datasets found for symbol={symbol or '*'}")

    outputs: list[Path] = []
    total_bars = 0
    total_actions = 0
    written_symbols = 0
    for source_path in files:
        symbol_name = source_path.stem.removeprefix("symbol=")
        raw = pl.read_parquet(source_path)
        if "series" not in raw.columns:
            raw = raw.with_columns(pl.lit(series).alias("series"))
        frame = raw.filter(pl.col("series") == series)
        if frame.is_empty():
            continue
        matched_actions = _share_count_actions(
            symbol_name, series, actions, resolutions
        )
        derived = build_adjusted_price_and_return_frame(
            frame, matched_actions, as_of_date=as_of_date
        )
        output = (
            output_dir
            / f"provider={provider}"
            / f"series={series}"
            / f"symbol={symbol_name}.parquet"
        )
        manifest_path = output.with_suffix(".manifest.json")
        if output.exists() and not overwrite:
            raise FileExistsError(
                f"Adjusted-return output exists: {output}; use overwrite explicitly"
            )
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_suffix(".parquet.tmp")
        derived.write_parquet(temporary, compression="zstd")
        os.replace(temporary, output)
        source_sha = _sha256(source_path)
        output_sha = _sha256(output)
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "provider": provider,
            "symbol": symbol_name,
            "series": series,
            "source_path": str(source_path),
            "source_sha256": source_sha,
            "output_sha256": output_sha,
            "rows": derived.height,
            "first_date": derived["date"].min().isoformat(),
            "last_date": derived["date"].max().isoformat(),
            "as_of_date": (as_of_date or derived["date"].max()).isoformat(),
            "applied_action_count": len(matched_actions),
            "applied_action_ids": [action.event_id for action in matched_actions],
            "methodology": "Backward split/bonus price factors; dividends and other actions excluded",
            "raw_data_modified": False,
        }
        manifest_temporary = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
        manifest_temporary.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(manifest_temporary, manifest_path)
        outputs.append(output)
        written_symbols += 1
        total_bars += derived.height
        total_actions += len(matched_actions)

    summary: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "provider": provider,
        "series": series,
        "symbols": written_symbols,
        "rows": total_bars,
        "share_count_actions": total_actions,
        "actions_path": str(actions_path),
        "actions_sha256": _sha256(actions_path),
        "resolutions_path": str(resolutions_path),
        "resolutions_sha256": _sha256(resolutions_path),
        "output_paths": [str(path) for path in outputs],
        "methodology": {
            "raw_ohlcv_modified": False,
            "adjustment_types": ["split", "bonus"],
            "factor_timing": "backward; bar before ex-date receives factor",
            "return_definition": "adjusted_close_t / adjusted_close_previous_observed_bar - 1",
            "missing_bar_policy": "returns use previous observed bar and retain calendar gap",
            "dividends_adjusted": False,
        },
    }
    return AdjustedReturnBuildResult(outputs, summary)


def write_adjusted_return_summary(
    result: AdjustedReturnBuildResult, output: Path
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(
        json.dumps(result.summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, output)
