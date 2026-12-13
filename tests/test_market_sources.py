from datetime import date
from io import BytesIO
import zipfile

import polars as pl

from indian_equity_ai.ingestion import nse_bhavcopy


class FakeResponse:
    status_code = 200

    def __init__(self, content: bytes):
        self.content = content

    def raise_for_status(self):
        return None


class FakeClient:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get(self, url):
        csv = (
            "TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"
            "2026-12-11,RELIANCE,EQ,100,110,95,105,1000\n"
            "2026-12-11,RELIANCE,BE,100,110,95,105,500\n"
            "2026-12-11,BADSTOCK,EQ,100,90,95,95,100\n"
        )
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("bhavcopy.csv", csv)
        return FakeResponse(buffer.getvalue())


def test_fetch_nse_bhavcopy_filters_eq_and_invalid_rows(monkeypatch):
    monkeypatch.setattr(nse_bhavcopy.httpx, "Client", FakeClient)

    result = nse_bhavcopy.fetch_nse_bhavcopy(date(2026, 12, 11))

    assert result.select("symbol").to_series().to_list() == ["RELIANCE"]
    assert result.select("date").item() == date(2026, 12, 11)
    assert result.select("volume").item() == 1000
