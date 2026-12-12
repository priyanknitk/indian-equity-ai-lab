"""Provider interfaces. Implementations must respect provider terms and rate limits."""

from abc import ABC, abstractmethod
from datetime import date

import polars as pl


class HistoricalDataProvider(ABC):
    """Adapter contract for daily historical OHLCV data."""

    @abstractmethod
    def fetch_daily(
        self, symbol: str, start: date, end: date
    ) -> pl.DataFrame:
        """Return daily bars with date, symbol, open, high, low, close, volume."""
        raise NotImplementedError
