from datetime import date
from io import BytesIO

import polars as pl

from indian_equity_ai.ingestion import tejhq


class FakeResponse:
    status_code = 200

    def __init__(self, content: bytes):
        self.content = content

    def raise_for_status(self):
        return None


class FakeClient:
    calls = 0
    parquet = b""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get(self, url):
        type(self).calls += 1
        return FakeResponse(type(self).parquet)


def _source_parquet():
    frame = pl.DataFrame(
        {
            "date": [
                date(2025, 1, 2), date(2025, 1, 2),
                date(2025, 1, 3), date(2025, 1, 2),
            ],
            "symbol": ["RELIANCE", "INFY", "RELIANCE", "ABC"],
            "series": ["EQ", "EQ", "EQ", "BE"],
            "isin": [
                "INE002A01018", "INE009A01021", "INE002A01018", "INE000X01000",
            ],
            "open": [100.0, 200.0, 101.0, 300.0],
            "high": [110.0, 210.0, 111.0, 310.0],
            "low": [90.0, 190.0, 91.0, 290.0],
            "close": [105.0, 205.0, 106.0, 305.0],
            "volume": [1000, 2000, 1100, 3000],
        }
    )
    buffer = BytesIO()
    frame.write_parquet(buffer)
    return buffer.getvalue()


def test_tejhq_downloads_year_once_and_filters_symbol(monkeypatch, tmp_path):
    FakeClient.calls = 0
    FakeClient.parquet = _source_parquet()
    monkeypatch.setattr(tejhq.httpx, "Client", FakeClient)

    provider = tejhq.TejHQHistoricalProvider(cache_dir=tmp_path)
    result = provider.fetch_daily("RELIANCE", date(2025, 1, 1), date(2025, 1, 31))
    provider.fetch_daily("INFY", date(2025, 1, 1), date(2025, 1, 31))

    assert result.select("symbol").to_series().to_list() == ["RELIANCE", "RELIANCE"]
    assert set(result["series"].to_list()) == {"EQ"}
    assert set(result["isin"].to_list()) == {"INE002A01018"}
    assert result["exchange_instrument_id"].null_count() == result.height
    assert FakeClient.calls == 1


def test_tejhq_fetches_full_eq_universe_in_one_pass(monkeypatch, tmp_path):
    FakeClient.calls = 0
    FakeClient.parquet = _source_parquet()
    monkeypatch.setattr(tejhq.httpx, "Client", FakeClient)

    provider = tejhq.TejHQHistoricalProvider(cache_dir=tmp_path)
    result = provider.fetch_universe(date(2025, 1, 1), date(2025, 1, 31))

    assert set(result["symbol"].unique().to_list()) == {"RELIANCE", "INFY"}
    assert result.height == 3
    assert FakeClient.calls == 1


def test_tejhq_allows_missing_isin(monkeypatch, tmp_path):
    FakeClient.calls = 0
    buffer = BytesIO()
    pl.read_parquet(
        BytesIO(_source_parquet())
    ).drop("isin").write_parquet(buffer)
    FakeClient.parquet = buffer.getvalue()
    monkeypatch.setattr(tejhq.httpx, "Client", FakeClient)

    result = tejhq.TejHQHistoricalProvider(cache_dir=tmp_path).fetch_universe(
        date(2025, 1, 1), date(2025, 1, 31)
    )

    assert result.height == 3
    assert result["isin"].null_count() == result.height
    assert set(result["series"].to_list()) == {"EQ"}
