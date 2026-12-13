"""Historical daily OHLCV adapter for the public TejHQ Hugging Face dataset."""

from datetime import date
from io import BytesIO

import httpx
import polars as pl

from indian_equity_ai.ingestion.providers import HistoricalDataProvider

BASE_URL = "https://huggingface.co/datasets/tejhq/indian-markets/resolve/main"


class TejHQHistoricalProvider(HistoricalDataProvider):
    """Read raw NSE EOD OHLCV Parquet published by TejHQ."""

    name = "tejhq"

    def __init__(self, timeout: float = 60.0) -> None:
        self.timeout = timeout

    def fetch_daily(
        self,
        symbol: str,
        start: date,
        end: date,
        provider_instrument_id: str | None = None,
    ) -> pl.DataFrame:
        del provider_instrument_id
        if start > end:
            raise ValueError("start must be on or before end")

        frames: list[pl.DataFrame] = []
        with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
            for year in range(start.year, end.year + 1):
                url = f"{BASE_URL}/nse/year={year}/nse_{year}.parquet"
                response = client.get(url)
                if response.status_code == 404:
                    continue
                response.raise_for_status()
                yearly = pl.read_parquet(BytesIO(response.content))
                required = {"date", "symbol", "open", "high", "low", "close", "volume"}
                missing = required - set(yearly.columns)
                if missing:
                    raise ValueError(f"TejHQ dataset missing columns: {sorted(missing)}")
                selected = yearly.filter(
                    (pl.col("symbol") == symbol.upper())
                    & (pl.col("date") >= start)
                    & (pl.col("date") <= end)
                    & (pl.col("series") == "EQ")
                ).select("date", "symbol", "open", "high", "low", "close", "volume")
                if not selected.is_empty():
                    frames.append(selected)

        if not frames:
            return pl.DataFrame(
                schema={
                    "date": pl.Date, "symbol": pl.String, "open": pl.Float64,
                    "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
                    "volume": pl.Int64,
                }
            )
        return pl.concat(frames).sort("date")
