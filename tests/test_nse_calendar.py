from datetime import date

import polars as pl

from indian_equity_ai import cli
from indian_equity_ai.ingestion.nse_calendar import is_nse_session_candidate


def test_muhurat_trading_sunday_is_a_session_candidate():
    assert is_nse_session_candidate(date(2026, 11, 8))


def test_ordinary_sunday_is_not_a_session_candidate():
    assert not is_nse_session_candidate(date(2026, 11, 15))


def test_weekday_remains_a_session_candidate():
    assert is_nse_session_candidate(date(2026, 11, 9))


def test_range_importer_fetches_muhurat_sunday(monkeypatch, tmp_path):
    trading_day = date(2026, 11, 8)
    fetched = []
    written = []
    frame = pl.DataFrame(
        {
            "date": [trading_day],
            "symbol": ["RELIANCE"],
            "open": [100.0],
            "high": [110.0],
            "low": [95.0],
            "close": [105.0],
            "volume": [1000],
        }
    )

    def fake_fetch(day):
        fetched.append(day)
        return frame

    monkeypatch.setattr(cli, "fetch_nse_bhavcopy", fake_fetch)
    monkeypatch.setattr(
        cli, "write_symbol_dataset",
        lambda *args, **kwargs: written.append((args, kwargs)),
    )
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)

    cli.ingest_nse_range(
        "2026-11-08", "2026-11-08", tmp_path, sleep_seconds=0
    )

    assert fetched == [trading_day]
    assert len(written) == 1


def test_range_importer_skips_ordinary_sunday(monkeypatch, tmp_path):
    fetched = []
    monkeypatch.setattr(cli, "fetch_nse_bhavcopy", lambda day: fetched.append(day))

    cli.ingest_nse_range(
        "2026-11-15", "2026-11-15", tmp_path, sleep_seconds=0
    )

    assert fetched == []
