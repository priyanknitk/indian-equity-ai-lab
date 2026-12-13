import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

from indian_equity_ai.ingestion.nse_corporate_actions import (
    write_canonical_corporate_actions_csv,
)
from indian_equity_ai.reference.adjusted_returns import (
    build_adjusted_price_and_return_frame,
    build_provider_adjusted_returns,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    CorporateActionIdentityResolution,
    write_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_actions import CorporateAction


def _bars() -> pl.DataFrame:
    return pl.DataFrame({
        "date": [
            date(2025, 1, 1),
            date(2025, 1, 2),
            date(2025, 1, 3),
        ],
        "symbol": ["ABC"] * 3,
        "series": ["EQ"] * 3,
        "isin": ["INE000A01000"] * 3,
        "exchange_instrument_id": ["1001"] * 3,
        "open": [100.0, 50.0, 52.0],
        "high": [105.0, 55.0, 54.0],
        "low": [95.0, 49.0, 50.0],
        "close": [102.0, 52.0, 53.0],
        "volume": [1000, 2100, 2200],
    })


def _action() -> CorporateAction:
    return CorporateAction(
        symbol="ABC",
        series="EQ",
        isin="INE000A01000",
        action_type="split",
        ex_date=date(2025, 1, 2),
        source="NSE",
        shares_per_old_share=Decimal(2),
    )


def test_adjusted_frame_applies_backward_price_factor_and_returns():
    derived = build_adjusted_price_and_return_frame(_bars(), [_action()])

    assert derived["adjustment_factor"].to_list() == [0.5, 1.0, 1.0]
    assert derived["adjusted_close"].to_list() == [51.0, 52.0, 53.0]
    assert derived["adjusted_close_return"][0] is None
    assert derived["adjusted_close_return"][1] == pytest.approx(52.0 / 51.0 - 1)
    assert derived["raw_close_return"][1] == pytest.approx(52.0 / 102.0 - 1)
    assert derived["calendar_days_from_previous_bar"].to_list() == [None, 1, 1]
    assert derived["applied_action_ids"].to_list()[0] == _action().event_id
    assert derived["applied_action_ids"].to_list()[1] == ""


def test_adjusted_frame_compounds_same_date_actions():
    split = _action()
    bonus = CorporateAction(
        symbol="ABC",
        series="EQ",
        isin="INE000A01000",
        action_type="bonus",
        ex_date=split.ex_date,
        source="NSE",
        shares_per_old_share=Decimal("1.5"),
    )

    derived = build_adjusted_price_and_return_frame(_bars(), [split, bonus])

    assert derived["adjustment_factor"][0] == pytest.approx(1 / 3)
    assert derived["adjustment_factor"][1] == 1


def test_adjusted_frame_respects_as_of_cutoff():
    future = CorporateAction(
        symbol="ABC",
        series="EQ",
        isin="INE000A01000",
        action_type="split",
        ex_date=date(2025, 2, 1),
        source="NSE",
        shares_per_old_share=Decimal(10),
    )

    derived = build_adjusted_price_and_return_frame(
        _bars(), [future], as_of_date=date(2025, 1, 31)
    )

    assert derived["adjustment_factor"].to_list() == [1.0, 1.0, 1.0]


def test_adjusted_frame_rejects_multiple_symbols():
    bars = _bars()
    bars = pl.concat([
        bars,
        bars.with_columns(
            pl.lit("XYZ").alias("symbol"),
            pl.lit("INE000B01000").alias("isin"),
        ),
    ])

    with pytest.raises(ValueError, match="one symbol and one series"):
        build_adjusted_price_and_return_frame(bars, [])


def _write_actions_and_resolutions(tmp_path: Path, action: CorporateAction) -> tuple[Path, Path]:
    actions_path = tmp_path / "actions.csv"
    write_canonical_corporate_actions_csv([action], actions_path)
    resolutions_path = tmp_path / "resolutions.csv"
    write_corporate_action_resolution_csv([
        CorporateActionIdentityResolution(
            event_id=action.event_id,
            symbol=action.symbol,
            resolved_symbol=action.symbol,
            series=action.series or "EQ",
            isin=action.isin or "",
            action_type=action.action_type,
            ex_date=action.ex_date,
            resolution_status="resolved_from_exact_identity_observation",
            reason="Exact-date identity",
        )
    ], resolutions_path)
    return actions_path, resolutions_path


def test_provider_builder_writes_derived_dataset_and_manifest(tmp_path):
    action = _action()
    actions_path, resolutions_path = _write_actions_and_resolutions(tmp_path, action)
    source_dir = tmp_path / "raw" / "provider=tejhq" / "interval=1d"
    source_dir.mkdir(parents=True)
    source = source_dir / "symbol=ABC.parquet"
    _bars().write_parquet(source)
    before = hashlib.sha256(source.read_bytes()).hexdigest()

    result = build_provider_adjusted_returns(
        actions_path,
        resolutions_path,
        tmp_path / "raw",
        tmp_path / "derived",
        symbol="ABC",
    )

    output = result.outputs[0]
    assert output.exists()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    stored = pl.read_parquet(output)
    assert stored.height == 3
    assert stored["adjusted_close"].to_list() == [51.0, 52.0, 53.0]
    manifest = json.loads(output.with_suffix(".manifest.json").read_text())
    assert manifest["source_sha256"] == before
    assert manifest["raw_data_modified"] is False
    assert manifest["applied_action_count"] == 1
    assert result.summary["rows"] == 3


def test_provider_builder_requires_explicit_overwrite(tmp_path):
    action = _action()
    actions_path, resolutions_path = _write_actions_and_resolutions(tmp_path, action)
    source_dir = tmp_path / "raw" / "provider=tejhq" / "interval=1d"
    source_dir.mkdir(parents=True)
    _bars().write_parquet(source_dir / "symbol=ABC.parquet")

    build_provider_adjusted_returns(
        actions_path,
        resolutions_path,
        tmp_path / "raw",
        tmp_path / "derived",
        symbol="ABC",
    )
    with pytest.raises(FileExistsError, match="overwrite"):
        build_provider_adjusted_returns(
            actions_path,
            resolutions_path,
            tmp_path / "raw",
            tmp_path / "derived",
            symbol="ABC",
        )


def test_provider_builder_uses_only_resolved_split_bonus_actions(tmp_path):
    action = _action()
    actions_path, resolutions_path = _write_actions_and_resolutions(tmp_path, action)
    source_dir = tmp_path / "raw" / "provider=tejhq" / "interval=1d"
    source_dir.mkdir(parents=True)
    _bars().write_parquet(source_dir / "symbol=ABC.parquet")

    result = build_provider_adjusted_returns(
        actions_path,
        resolutions_path,
        tmp_path / "raw",
        tmp_path / "derived",
        symbol="ABC",
        overwrite=True,
    )
    stored = pl.read_parquet(result.outputs[0])
    assert stored["adjustment_factor"].to_list() == [0.5, 1.0, 1.0]
    assert result.summary["share_count_actions"] == 1
