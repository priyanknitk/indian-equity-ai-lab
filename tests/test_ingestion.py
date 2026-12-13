import json
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from indian_equity_ai.ingestion.pipeline import ingest_symbols
from indian_equity_ai.ingestion.storage import write_symbol_dataset
from indian_equity_ai.ingestion.upstox import (
    UpstoxError,
    UpstoxHistoricalProvider,
    select_nse_equity_key,
)


class FakeProvider:
    name = "fake"

    def fetch_daily(self, symbol, start, end, provider_instrument_id=None):
        return pl.DataFrame({
            "date": [date(2025, 1, 2), date(2025, 1, 3)],
            "symbol": [symbol, symbol],
            "open": [100.0, 101.0],
            "high": [105.0, 106.0],
            "low": [98.0, 99.0],
            "close": [103.0, 104.0],
            "volume": [1000, 1100],
        })


def test_ingestion_writes_parquet_and_manifest(tmp_path: Path) -> None:
    paths = ingest_symbols(
        FakeProvider(), {"RELIANCE": "fake-id"},
        date(2025, 1, 1), date(2025, 1, 5), tmp_path,
    )
    assert len(paths) == 1
    assert paths[0].exists()
    assert pl.read_parquet(paths[0]).height == 2
    manifest = json.loads(paths[0].with_suffix(".manifest.json").read_text())
    assert manifest["provider"] == "fake"
    assert manifest["rows"] == 2
    assert manifest["schema_version"] == 2
    assert len(manifest["sha256"]) == 64


def test_ingestion_upserts_without_duplicate_dates(tmp_path: Path) -> None:
    frame = FakeProvider().fetch_daily("RELIANCE", date(2025, 1, 1), date(2025, 1, 5))
    write_symbol_dataset(frame, tmp_path, "fake", "RELIANCE", "2025-01-01", "2025-01-03")
    write_symbol_dataset(frame, tmp_path, "fake", "RELIANCE", "2025-01-02", "2025-01-04")
    target = tmp_path / "provider=fake" / "interval=1d" / "symbol=RELIANCE.parquet"
    assert pl.read_parquet(target).height == 2


def test_upsert_enriches_legacy_schema_with_identity_columns(tmp_path: Path) -> None:
    legacy = FakeProvider().fetch_daily(
        "RELIANCE", date(2025, 1, 1), date(2025, 1, 5)
    ).head(1)
    write_symbol_dataset(
        legacy, tmp_path, "fake", "RELIANCE", "2025-01-02", "2025-01-02"
    )

    enriched = pl.DataFrame({
        "date": [date(2025, 1, 3)],
        "symbol": ["RELIANCE"],
        "series": ["EQ"],
        "isin": ["INE002A01018"],
        "exchange_instrument_id": ["2885"],
        "open": [101.0],
        "high": [106.0],
        "low": [99.0],
        "close": [104.0],
        "volume": [1100],
    })
    target = write_symbol_dataset(
        enriched, tmp_path, "fake", "RELIANCE", "2025-01-03", "2025-01-03"
    )
    stored = pl.read_parquet(target).sort("date")

    assert stored.columns == [
        "date", "symbol", "open", "high", "low", "close", "volume",
        "series", "isin", "exchange_instrument_id",
    ]
    assert stored["isin"].to_list() == [None, "INE002A01018"]
    assert stored["exchange_instrument_id"].to_list() == [None, "2885"]


def test_upstox_requires_instrument_id() -> None:
    provider = UpstoxHistoricalProvider("test-token")
    with pytest.raises(ValueError, match="instrument key"):
        provider.fetch_daily("RELIANCE", date(2025, 1, 1), date(2025, 1, 3))


def test_upstox_rejects_ranges_over_decade() -> None:
    provider = UpstoxHistoricalProvider("test-token")
    with pytest.raises(ValueError, match="decade"):
        provider.fetch_daily(
            "RELIANCE", date(2000, 1, 1), date(2011, 1, 1), "NSE_EQ|TEST"
        )


def test_instrument_resolution_selects_exact_nse_equity() -> None:
    records = [
        {"exchange": "BSE", "segment": "BSE_EQ", "instrument_type": "A",
         "trading_symbol": "RELIANCE", "instrument_key": "BSE_EQ|INE002A01018"},
        {"exchange": "NSE", "segment": "NSE_FO", "instrument_type": "FUT",
         "trading_symbol": "RELIANCE", "instrument_key": "NSE_FO|123"},
        {"exchange": "NSE", "segment": "NSE_EQ", "instrument_type": "EQ",
         "trading_symbol": "RELIANCE", "instrument_key": "NSE_EQ|INE002A01018"},
    ]
    assert select_nse_equity_key("reliance", records) == "NSE_EQ|INE002A01018"


def test_instrument_resolution_rejects_ambiguous_results() -> None:
    record = {"exchange": "NSE", "segment": "NSE_EQ", "instrument_type": "EQ",
              "trading_symbol": "RELIANCE", "instrument_key": "NSE_EQ|INE002A01018"}
    with pytest.raises(UpstoxError, match="found 2"):
        select_nse_equity_key("RELIANCE", [record, record])
