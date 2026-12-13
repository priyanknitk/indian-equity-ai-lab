"""Small exchange-session calendar for NSE Bhavcopy range ingestion.

Weekdays remain candidates because holidays are confirmed by the absence of a
published Bhavcopy. Exceptional weekend sessions must be listed explicitly
from the exchange's published calendar.
"""

from datetime import date

# Confirmed NSE special trading sessions that fall on weekends.
# Extend this set when NSE publishes additional special-session dates.
NSE_SPECIAL_WEEKEND_SESSIONS = frozenset({
    date(2026, 11, 8),  # Diwali Muhurat Trading
})


def is_nse_session_candidate(day: date) -> bool:
    """Return whether a date should be checked for a published NSE Bhavcopy."""
    return day.weekday() < 5 or day in NSE_SPECIAL_WEEKEND_SESSIONS
