"""Upstox instrument resolution and Historical Candle API V3 adapter."""

from datetime import date, datetime
from urllib.parse import quote

import httpx
import polars as pl

from indian_equity_ai.ingestion.providers import CANONICAL_COLUMNS


class UpstoxError(RuntimeError):
    """Raised when the Upstox API returns an unusable response."""


def select_nse_equity_key(symbol: str, instruments: list[dict]) -> str:
    """Select the exact NSE cash-equity instrument, rejecting ambiguous matches."""
    matches = [
        item for item in instruments
        if item.get("exchange") == "NSE"
        and item.get("segment") == "NSE_EQ"
        and item.get("instrument_type") == "EQ"
        and str(item.get("trading_symbol", "")).upper() == symbol.upper()
        and item.get("instrument_key")
    ]
    if len(matches) != 1:
        raise UpstoxError(
            f"Expected one NSE_EQ/EQ instrument for {symbol}, found {len(matches)}"
        )
    return str(matches[0]["instrument_key"])


class UpstoxHistoricalProvider:
    """Fetch daily OHLCV bars using an Upstox access token."""

    name = "upstox"

    def __init__(self, access_token: str, timeout: float = 30.0) -> None:
        if not access_token.strip():
            raise ValueError("UPSTOX_ACCESS_TOKEN must not be empty")
        self._headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {access_token}",
        }
        self._timeout = timeout

    def resolve_equity_instrument_key(self, symbol: str) -> str:
        """Resolve a trading symbol to its unique NSE cash-equity instrument key."""
        try:
            response = httpx.get(
                "https://api.upstox.com/v2/instruments/search",
                headers=self._headers,
                params={
                    "query": symbol,
                    "exchanges": "NSE",
                    "segments": "EQ",
                    "page_number": 1,
                    "records": 30,
                },
                timeout=self._timeout,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise UpstoxError(f"Instrument lookup failed for {symbol}: {exc}") from exc
        if payload.get("status") != "success":
            raise UpstoxError(f"Upstox instrument lookup failed for {symbol}: {payload}")
        return select_nse_equity_key(symbol, payload.get("data", []))

    def fetch_daily(
        self, symbol: str, start: date, end: date,
        provider_instrument_id: str | None = None,
    ) -> pl.DataFrame:
        """Fetch one daily candle series. The instrument ID is an Upstox instrument key."""
        if start > end:
            raise ValueError("start must be on or before end")
        if not provider_instrument_id:
            raise ValueError(f"No Upstox instrument key configured for {symbol}")
        if (end - start).days > 3663:
            raise ValueError("Upstox V3 daily requests are limited to a decade; split the range")

        encoded_key = quote(provider_instrument_id, safe="")
        url = (
            f"https://api.upstox.com/v3/historical-candle/{encoded_key}"
            f"/days/1/{end.isoformat()}/{start.isoformat()}"
        )
        try:
            response = httpx.get(url, headers=self._headers, timeout=self._timeout)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise UpstoxError(f"Upstox request failed for {symbol}: {exc}") from exc

        if payload.get("status") != "success":
            raise UpstoxError(f"Upstox returned an unsuccessful response for {symbol}: {payload}")

        candles = payload.get("data", {}).get("candles", [])
        rows = []
        for candle in candles:
            if len(candle) < 6:
                raise UpstoxError(f"Malformed candle returned for {symbol}: {candle}")
            timestamp = datetime.fromisoformat(str(candle[0]))
            rows.append({
                "date": timestamp.date(),
                "symbol": symbol.upper(),
                "open": float(candle[1]),
                "high": float(candle[2]),
                "low": float(candle[3]),
                "close": float(candle[4]),
                "volume": int(candle[5]),
            })

        if not rows:
            return pl.DataFrame(schema={
                "date": pl.Date, "symbol": pl.String, "open": pl.Float64,
                "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
                "volume": pl.Int64,
            })
        return pl.DataFrame(rows).select(CANONICAL_COLUMNS).sort("date")
