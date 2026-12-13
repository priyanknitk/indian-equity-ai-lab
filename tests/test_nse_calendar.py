from datetime import date

from indian_equity_ai.ingestion.nse_calendar import is_nse_session_candidate


def test_muhurat_trading_sunday_is_a_session_candidate():
    assert is_nse_session_candidate(date(2026, 11, 8))


def test_ordinary_sunday_is_not_a_session_candidate():
    assert not is_nse_session_candidate(date(2026, 11, 15))


def test_weekday_remains_a_session_candidate():
    assert is_nse_session_candidate(date(2026, 11, 9))
