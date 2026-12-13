from datetime import date
from decimal import Decimal

import polars as pl

from indian_equity_ai.reference.corporate_action_adjustment_audit import (
    _select_identity_bars,
    build_corporate_action_adjustment_audit,
    run_corporate_action_adjustment_comparison,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    CorporateActionIdentityResolution,
    write_corporate_action_resolution_csv,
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
        shares_per_old_share=Decimal(2),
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
        shares_per_old_share=Decimal(2),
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
        shares_per_old_share=Decimal(2),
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


def _write_all_series_day(root, day, rows):
    partition = (
        root / "provider=nse_cm_all_series" / "interval=1d"
        / f"year={day[:4]}" / f"date={day}.parquet"
    )
    partition.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        rows, schema_overrides={"isin": pl.String, "exchange_instrument_id": pl.String}
    ).write_parquet(partition)


def _all_series_row(day, symbol, series, isin, close, exchange_instrument_id=None):
    return {
        "date": date.fromisoformat(day), "symbol": symbol, "series": series,
        "isin": isin, "exchange_instrument_id": exchange_instrument_id,
        "open": close, "high": close + 1, "low": close - 1,
        "close": close, "volume": 1000,
    }


def _all_series_event_and_resolution(isin="INE000A01000", series="SM"):
    event = CorporateAction(
        symbol="NEW", series=series, action_type="split",
        ex_date=date(2024, 1, 2), source="NSE",
        shares_per_old_share=Decimal(2), isin=isin,
    )
    resolution = CorporateActionIdentityResolution(
        event_id=event.event_id, symbol=event.symbol, resolved_symbol="NEW",
        series=series, isin=isin or "", action_type="split",
        ex_date=event.ex_date,
        resolution_status="resolved_from_exact_identity_observation",
        reason="Exact-date identity evidence",
    )
    return event, resolution


def test_all_series_audit_matches_isin_and_series_across_symbol_transition(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row("2024-01-01", "OLD", "SM", "INE000A01000", 100.0),
        _all_series_row("2024-01-01", "OLD", "EQ", "INE000A01000", 200.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row("2024-01-02", "NEW", "SM", "INE000A01000", 51.0),
        _all_series_row("2024-01-02", "NEW", "EQ", "INE000A01000", 99.0),
    ])
    event, resolution = _all_series_event_and_resolution()

    rows, summary = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "ready_for_review"
    assert rows[0]["market_identity_match"] == "isin_and_series"
    assert rows[0]["previous_bar_symbol"] == "OLD"
    assert rows[0]["ex_date_symbol"] == "NEW"
    assert rows[0]["previous_bar_series"] == "SM"
    assert rows[0]["ex_date_series"] == "SM"
    assert rows[0]["previous_close"] == 100.0
    assert rows[0]["ex_date_open"] == 51.0
    assert summary["identity_match_method_counts"] == {"isin_and_series": 1}


def test_all_series_audit_labels_legacy_null_isin_fallback(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row("2024-01-01", "NEW", "SM", None, 100.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row("2024-01-02", "NEW", "SM", None, 51.0),
    ])
    event, resolution = _all_series_event_and_resolution()

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "ready_for_review"
    assert rows[0]["market_identity_match"] == "legacy_symbol_series"
    assert rows[0]["previous_bar_isin"] == ""


def test_all_series_audit_rejects_legacy_fallback_when_symbol_series_has_other_isin(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row("2024-01-01", "NEW", "SM", None, 100.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row("2024-01-02", "NEW", "SM", "INE000B01000", 51.0),
    ])
    event, resolution = _all_series_event_and_resolution()

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "ambiguous_market_identity"


def test_all_series_audit_rejects_missing_action_isin_with_multiple_market_isins(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row("2024-01-01", "NEW", "SM", "INE000A01000", 100.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row("2024-01-02", "NEW", "SM", "INE000B01000", 51.0),
    ])
    event = CorporateAction(
        symbol="NEW", series="SM", action_type="split",
        ex_date=date(2024, 1, 2), source="NSE",
        shares_per_old_share=Decimal(2),
    )
    resolution = CorporateActionIdentityResolution(
        event_id=event.event_id, symbol="NEW", resolved_symbol="NEW",
        series="SM", isin="", action_type="split", ex_date=event.ex_date,
        resolution_status="resolved_from_exact_identity_observation",
        reason="Exact-date symbol/series evidence without ISIN",
    )

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "ambiguous_market_identity"
    assert rows[0]["ex_date_isin"] == "INE000B01000"
    assert rows[0]["ex_date_close"] == 51.0


def test_provider_comparison_reports_events_recovered_by_all_series_data(tmp_path):
    data_dir = tmp_path / "raw"
    _write_all_series_day(data_dir, "2024-01-01", [
        _all_series_row("2024-01-01", "NEW", "SM", "INE000A01000", 100.0),
    ])
    _write_all_series_day(data_dir, "2024-01-02", [
        _all_series_row("2024-01-02", "NEW", "SM", "INE000A01000", 51.0),
    ])
    _, resolution = _all_series_event_and_resolution()
    actions_path = tmp_path / "actions.csv"
    actions_path.write_text(
        "symbol,series,isin,action_type,ex_date,shares_per_old_share,source\n"
        "NEW,SM,INE000A01000,split,2024-01-02,2,NSE\n",
        encoding="utf-8",
    )
    resolutions_path = tmp_path / "resolutions.csv"
    write_corporate_action_resolution_csv([resolution], resolutions_path)

    summary = run_corporate_action_adjustment_comparison(
        actions_path, resolutions_path, data_dir, tmp_path / "comparison"
    )

    assert summary["total_compared_events"] == 1
    assert summary["baseline_audit_status_counts"] == {"missing_symbol_dataset": 1}
    assert summary["candidate_audit_status_counts"] == {"ready_for_review": 1}
    assert summary["newly_ready_for_review"] == 1
    comparison = pl.read_csv(tmp_path / "comparison" / "provider_comparison.csv")
    assert comparison["newly_ready_for_review"][0]


def test_all_series_audit_reads_mixed_null_and_string_identity_schema(tmp_path):
    null_day = tmp_path / "provider=nse_cm_all_series" / "interval=1d" / "year=2024"
    null_day.mkdir(parents=True)
    pl.DataFrame({
        "date": [date(2024, 1, 1)],
        "symbol": ["NEW"],
        "series": ["SM"],
        "isin": ["INE000A01000"],
        "exchange_instrument_id": [None],
        "open": [100.0],
        "high": [101.0],
        "low": [99.0],
        "close": [100.0],
        "volume": [1000],
    }).with_columns(
        pl.col("exchange_instrument_id").cast(pl.Null)
    ).write_parquet(null_day / "date=2024-01-01.parquet")
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row(
            "2024-01-02", "NEW", "SM", "INE000A01000", 51.0, "12345"
        ),
    ])
    event, resolution = _all_series_event_and_resolution()

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "ready_for_review"
    assert rows[0]["previous_close"] == 100.0


def test_all_series_audit_accepts_different_predecessor_isin_with_event_scoped_instrument_id(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row(
            "2024-01-01", "OLD", "SM", "INE000B01000", 100.0, "12345"
        ),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row(
            "2024-01-02", "NEW", "SM", "INE000A01000", 51.0, "12345"
        ),
    ])
    event, resolution = _all_series_event_and_resolution()
    resolution = CorporateActionIdentityResolution(
        event_id=resolution.event_id,
        symbol=resolution.symbol,
        resolved_symbol=resolution.resolved_symbol,
        series=resolution.series,
        isin=resolution.isin,
        action_type=resolution.action_type,
        ex_date=resolution.ex_date,
        resolution_status=resolution.resolution_status,
        reason=resolution.reason,
        exchange_instrument_ids=("12345",),
    )

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "ready_for_review"
    assert rows[0]["previous_bar_isin"] == "INE000B01000"
    assert rows[0]["ex_date_isin"] == "INE000A01000"
    assert rows[0]["previous_bar_identity_match"] == "event_instrument_id_and_series"
    assert rows[0]["previous_close"] == 100.0
    assert rows[0]["ex_date_close"] == 51.0


def test_all_series_audit_rejects_different_predecessor_isin_without_matching_event_id(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row(
            "2024-01-01", "NEW", "SM", "INE000B01000", 100.0, "99999"
        ),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row(
            "2024-01-02", "NEW", "SM", "INE000A01000", 51.0, "12345"
        ),
    ])
    event, resolution = _all_series_event_and_resolution()
    resolution = CorporateActionIdentityResolution(
        event_id=resolution.event_id,
        symbol=resolution.symbol,
        resolved_symbol=resolution.resolved_symbol,
        series=resolution.series,
        isin=resolution.isin,
        action_type=resolution.action_type,
        ex_date=resolution.ex_date,
        resolution_status=resolution.resolution_status,
        reason=resolution.reason,
        exchange_instrument_ids=("12345",),
    )

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "missing_previous_bar"
    assert rows[0]["ex_date_close"] == 51.0


def test_all_series_audit_retains_ex_date_fields_when_previous_bar_is_missing(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row(
            "2024-01-02", "NEW", "SM", "INE000A01000", 51.0, "12345"
        ),
    ])
    event, resolution = _all_series_event_and_resolution()
    resolution = CorporateActionIdentityResolution(
        event_id=resolution.event_id,
        symbol=resolution.symbol,
        resolved_symbol=resolution.resolved_symbol,
        series=resolution.series,
        isin=resolution.isin,
        action_type=resolution.action_type,
        ex_date=resolution.ex_date,
        resolution_status=resolution.resolution_status,
        reason=resolution.reason,
        exchange_instrument_ids=("12345",),
    )

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "missing_previous_bar"
    assert rows[0]["ex_date_symbol"] == "NEW"
    assert rows[0]["ex_date_series"] == "SM"
    assert rows[0]["ex_date_isin"] == "INE000A01000"
    assert rows[0]["ex_date_close"] == 51.0



def test_all_series_audit_marks_predecessor_stale_by_published_session_dates(tmp_path):
    # Jan 2 is an NSE session for other securities, but ABC has no bar that day.
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row("2024-01-01", "ABC", "SM", "INE000A01000", 100.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row("2024-01-02", "OTHER", "EQ", "INE000B01000", 200.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-03", [
        _all_series_row("2024-01-03", "ABC", "SM", "INE000A01000", 51.0),
    ])
    event, resolution = _all_series_event_and_resolution()
    event = CorporateAction(
        symbol=event.symbol, series=event.series, action_type=event.action_type,
        ex_date=date(2024, 1, 3), source=event.source,
        shares_per_old_share=event.shares_per_old_share, isin=event.isin,
    )
    resolution = CorporateActionIdentityResolution(
        event_id=event.event_id, symbol=event.symbol, resolved_symbol="ABC",
        series="SM", isin="INE000A01000", action_type="split",
        ex_date=event.ex_date,
        resolution_status="resolved_from_exact_identity_observation",
        reason="Exact-date identity evidence",
    )

    rows, summary = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "stale_previous_bar"
    assert rows[0]["previous_bar_date"] == "2024-01-01"
    assert rows[0]["calendar_days_from_previous_bar"] == 2
    assert rows[0]["observed_nse_sessions_since_previous_bar"] == 2
    assert rows[0]["previous_bar_freshness_status"] == "stale"
    assert rows[0]["ex_date_close"] == 51.0
    assert summary["audit_status_counts"] == {"stale_previous_bar": 1}


def test_all_series_audit_counts_friday_to_monday_as_one_session(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-05", [
        _all_series_row("2024-01-05", "ABC", "SM", "INE000A01000", 100.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-08", [
        _all_series_row("2024-01-08", "ABC", "SM", "INE000A01000", 51.0),
    ])
    event, resolution = _all_series_event_and_resolution()
    event = CorporateAction(
        symbol=event.symbol, series=event.series, action_type=event.action_type,
        ex_date=date(2024, 1, 8), source=event.source,
        shares_per_old_share=event.shares_per_old_share, isin=event.isin,
    )
    resolution = CorporateActionIdentityResolution(
        event_id=event.event_id, symbol=event.symbol, resolved_symbol="ABC",
        series="SM", isin="INE000A01000", action_type="split",
        ex_date=event.ex_date,
        resolution_status="resolved_from_exact_identity_observation",
        reason="Exact-date identity evidence",
    )

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "ready_for_review"
    assert rows[0]["calendar_days_from_previous_bar"] == 3
    assert rows[0]["observed_nse_sessions_since_previous_bar"] == 1
    assert rows[0]["previous_bar_freshness_status"] == "within_observed_limit"



def test_missing_ex_date_keeps_stale_predecessor_freshness_diagnostic(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row("2024-01-01", "ABC", "SM", "INE000A01000", 100.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row("2024-01-02", "OTHER", "EQ", "INE000B01000", 200.0),
    ])
    _write_all_series_day(tmp_path, "2024-01-03", [
        _all_series_row("2024-01-03", "OTHER", "EQ", "INE000B01000", 201.0),
    ])
    event, resolution = _all_series_event_and_resolution()
    event = CorporateAction(
        symbol=event.symbol, series=event.series, action_type=event.action_type,
        ex_date=date(2024, 1, 3), source=event.source,
        shares_per_old_share=event.shares_per_old_share, isin=event.isin,
    )
    resolution = CorporateActionIdentityResolution(
        event_id=event.event_id, symbol=event.symbol, resolved_symbol="ABC",
        series="SM", isin="INE000A01000", action_type="split",
        ex_date=event.ex_date,
        resolution_status="resolved_from_exact_identity_observation",
        reason="Exact-date identity evidence",
    )

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "missing_ex_date_bar"
    assert rows[0]["previous_bar_date"] == "2024-01-01"
    assert rows[0]["observed_nse_sessions_since_previous_bar"] == 2
    assert rows[0]["previous_bar_freshness_status"] == "stale"



def test_event_instrument_id_confirmation_requires_resolved_symbol_ex_date_row():
    market = pl.DataFrame([
        _all_series_row(
            "2024-01-01", "OLD", "SM", "INE000B01000", 100.0, "12345"
        ),
        _all_series_row(
            "2024-01-02", "OTHER", "SM", "INE000A01000", 51.0, "12345"
        ),
    ])

    selected, method, error = _select_identity_bars(
        market, "NEW", "SM", "INE000A01000",
        date(2024, 1, 2), ("12345",),
    )

    assert error is None
    assert method == "isin_and_series"
    assert selected.filter(pl.col("date") < date(2024, 1, 2)).is_empty()


def test_duplicate_null_isin_predecessor_is_deduplicated_after_identity_union(tmp_path):
    _write_all_series_day(tmp_path, "2024-01-01", [
        _all_series_row(
            "2024-01-01", "NEW", "SM", None, 100.0, "12345"
        ),
    ])
    _write_all_series_day(tmp_path, "2024-01-02", [
        _all_series_row(
            "2024-01-02", "NEW", "SM", "INE000A01000", 51.0, "12345"
        ),
    ])
    event, resolution = _all_series_event_and_resolution()
    resolution = CorporateActionIdentityResolution(
        event_id=resolution.event_id,
        symbol=resolution.symbol,
        resolved_symbol=resolution.resolved_symbol,
        series=resolution.series,
        isin=resolution.isin,
        action_type=resolution.action_type,
        ex_date=resolution.ex_date,
        resolution_status=resolution.resolution_status,
        reason=resolution.reason,
        exchange_instrument_ids=("12345",),
    )

    rows, _ = build_corporate_action_adjustment_audit(
        [event], [resolution], tmp_path, "nse_cm_all_series"
    )

    assert rows[0]["audit_status"] == "ready_for_review"
    assert rows[0]["previous_bar_date"] == "2024-01-01"
    assert rows[0]["previous_bar_identity_match"] == "isin_and_event_instrument_id_series"
