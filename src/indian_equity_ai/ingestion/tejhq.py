"""Historical daily OHLCV adapter for the public TejHQ Hugging Face dataset."""

from datetime import date
from pathlib import Path

import httpx
import polars as pl

from indian_equity_ai.ingestion.providers import HistoricalDataProvider

BASE_URL = "https://huggingface.co/datasets/tejhq/indian-markets/resolve/main"


class TejHQHistoricalProvider(HistoricalDataProvider):
    """Read raw NSE EOD OHLCV Parquet published by TejHQ."""

    name = "tejhq"

    def __init__(
        self, timeout: float = 60.0, cache_dir: Path = Path("data/cache/tejhq")
    ) -> None:
        self.timeout = timeout
        self.cache_dir = cache_dir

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
                parquet_path = self._year_file(year, client)
                if parquet_path is None:
                    continue
                lazy = pl.scan_parquet(parquet_path)
                required = {
                    "date", "symbol", "series", "open", "high", "low", "close", "volume"
                }
                missing = required - set(lazy.collect_schema().names())
                if missing:
                    raise ValueError(f"TejHQ dataset missing columns: {sorted(missing)}")
                selected = lazy.filter(
                    (pl.col("symbol") == symbol.upper())
                    & (pl.col("date") >= start)
                    & (pl.col("date") <= end)
                    & (pl.col("series") == "EQ")
                ).select(
                    "date", "symbol", "open", "high", "low", "close", "volume"
                ).collect()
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

    def _year_file(self, year: int, client: httpx.Client) -> Path | None:
        """Download each annual rollup once and reuse it across symbol requests."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self.cache_dir / f"nse_{year}.parquet"
        if path.exists():
            return path

        url = f"{BASE_URL}/nse/year={year}/nse_{year}.parquet"
        response = client.get(url)
        if response.status_code == 404:
            return None
        response.raise_for_status()

        temporary = path.with_suffix(".parquet.tmp")
        temporary.write_bytes(response.content)
        temporary.replace(path)
        return path
