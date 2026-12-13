"""Provider-neutral contract for historical market data."""

from abc import ABC, abstractmethod
from datetime import date

import polars as pl

CANONICAL_COLUMNS = ["date", "symbol", "open", "high", "low", "close", "volume"]
# Nullable row-level metadata. Adapters may omit unavailable values/columns for
# legacy providers, while NSE and TejHQ emit the enriched form when possible.
IDENTITY_COLUMNS = ["series", "isin", "exchange_instrument_id"]
CANONICAL_COLUMNS_WITH_IDENTITY = [
    "date", "symbol", "series", "isin", "exchange_instrument_id",
    "open", "high", "low", "close", "volume",
]


class HistoricalDataProvider(ABC):
    """Adapter contract for daily OHLCV data."""

    name: str

    @abstractmethod
    def fetch_daily(
        self, symbol: str, start: date, end: date, provider_instrument_id: str | None = None
    ) -> pl.DataFrame:
        """Fetch daily bars for one instrument, inclusive of start and end."""
        raise NotImplementedError
