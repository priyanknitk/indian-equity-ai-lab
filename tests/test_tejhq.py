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


def test_tejhq_downloads_year_once_and_filters_symbol(monkeypatch, tmp_path):
    frame = pl.DataFrame(
        {
            "date": [date(2025, 1, 2), date(2025, 1, 2)],
            "symbol": ["RELIANCE", "INFY"],
            "series": ["EQ", "EQ"],
            "open": [100.0, 200.0],
            "high": [110.0, 210.0],
            "low": [90.0, 190.0],
            "close": [105.0, 205.0],
            "volume": [1000, 2000],
        }
    )
    buffer = BytesIO()
    frame.write_parquet(buffer)
    FakeClient.calls = 0
    FakeClient.parquet = buffer.getvalue()
    monkeypatch.setattr(tejhq.httpx, "Client", FakeClient)

    provider = tejhq.TejHQHistoricalProvider(cache_dir=tmp_path)
    result = provider.fetch_daily("RELIANCE", date(2025, 1, 1), date(2025, 1, 31))
    provider.fetch_daily("INFY", date(2025, 1, 1), date(2025, 1, 31))

    assert result.select("symbol").to_series().to_list() == ["RELIANCE"]
    assert FakeClient.calls == 1
