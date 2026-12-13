from datetime import date
from decimal import Decimal

import polars as pl

from indian_equity_ai.reference.corporate_action_adjustment_audit import (
    build_corporate_action_adjustment_audit,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    CorporateActionIdentityResolution,
)
from indian_equity_ai.reference.corporate_actions import CorporateAction


def test_audit_reports_expected_and_observed_price_scale_without_mutating_raw_bars(tmp_path):
    symbol_dir = tmp_path / "provider=tejhq" / "interval=1d"
    symbol_dir.mkdir(parents=True)
    bars_path = symbol_dir / "symbol=ABC.parquet"
    raw = pl.DataFrame({
        "date": [date(2024, 1, 1), date(2024, 1, 2)],
        "symbol": ["ABC", "ABC"],
        "open": [100.0, 51.0],
        "high": [102.0, 53.0],
        "low": [99.0, 50.0],
        "close": [101.0, 52.0],
        "volume": [1000, 2200],
    })
    raw.write_parquet(bars_path)
    before = bars_path.read_bytes()

    event = CorporateAction(
        symbol="ABC",
        series="EQ",
        action_type="split",
        ex_date=date(2024, 1, 2),
        source="NSE",
        shares_per_old_share=Decimal("2"),
    )
    resolution = CorporateActionIdentityResolution(
        event_id=event.event_id,
        symbol="ABC",
        resolved_symbol="ABC",
        series="EQ",
        isin="INE000A01000",
        action_type="split",
        ex_date=event.ex_date,
        resolution_status="resolved_from_exact_identity_observation",
        reason="Exact-date MII observation",
    )

    rows, summary = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path
    )

    assert len(rows) == 1
    row = rows[0]
    assert row["audit_status"] == "ready_for_review"
    assert row["previous_close"] == 101.0
    assert row["ex_date_open"] == 51.0
    assert row["expected_post_pre_price_ratio"] == 0.5
    assert row["observed_open_previous_close_ratio"] == 51.0 / 101.0
    assert row["open_ratio_deviation_pct"] is not None
    assert summary["rows_with_raw_pre_and_ex_date_bars"] == 1
    assert summary["policy"]["raw_ohlcv_modified"] is False
    assert bars_path.read_bytes() == before


def test_audit_marks_missing_ex_date_bar_as_diagnostic(tmp_path):
    symbol_dir = tmp_path / "provider=tejhq" / "interval=1d"
    symbol_dir.mkdir(parents=True)
    pl.DataFrame({
        "date": [date(2024, 1, 1)],
        "symbol": ["ABC"],
        "open": [100.0],
        "high": [101.0],
        "low": [99.0],
        "close": [100.0],
        "volume": [1000],
    }).write_parquet(symbol_dir / "symbol=ABC.parquet")
    event = CorporateAction(
        symbol="ABC",
        series="EQ",
        action_type="bonus",
        ex_date=date(2024, 1, 2),
        source="NSE",
        shares_per_old_share=Decimal("2"),
    )
    resolution = CorporateActionIdentityResolution(
        event_id=event.event_id,
        symbol="ABC",
        resolved_symbol="ABC",
        series="EQ",
        isin="INE000A01000",
        action_type="bonus",
        ex_date=event.ex_date,
        resolution_status="resolved_from_exact_identity_observation",
        reason="Exact-date MII observation",
    )
    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path
    )
    assert rows[0]["audit_status"] == "missing_ex_date_bar"


def test_audit_does_not_treat_unresolved_identity_as_market_match(tmp_path):
    event = CorporateAction(
        symbol="ABC",
        series="EQ",
        action_type="bonus",
        ex_date=date(2024, 1, 2),
        source="NSE",
        shares_per_old_share=Decimal("2"),
    )
    resolution = CorporateActionIdentityResolution(
        event_id=event.event_id,
        symbol="ABC",
        resolved_symbol="",
        series="EQ",
        isin="",
        action_type="bonus",
        ex_date=event.ex_date,
        resolution_status="unresolved_no_exact_date_identity_evidence",
        reason="No exact-date identity",
    )
    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path
    )
    assert rows[0]["audit_status"] == "unresolved_identity"
