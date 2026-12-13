import zipfile
from datetime import date
from io import BytesIO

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
            "TradDt,TckrSymb,SctySrs,ISIN,FinInstrmId,"
            "OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"
            "2026-12-11,RELIANCE,EQ,ine002a01018,2885,100,110,95,105,1000\n"
            "2026-12-11,RELIANCE,BE,INE002A01018,2885,100,110,95,105,500\n"
            "2026-12-11,BADSTOCK,EQ,,999,100,90,95,95,100\n"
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
    assert result.select("series").item() == "EQ"
    assert result.select("isin").item() == "INE002A01018"
    assert result.select("exchange_instrument_id").item() == "2885"


def test_fetch_nse_bhavcopy_allows_missing_identity_fields(monkeypatch):
    class MissingIdentityClient(FakeClient):
        def get(self, url):
            csv = (
                "TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"
                "2026-12-11,RELIANCE,EQ,100,110,95,105,1000\n"
            )
            buffer = BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("bhavcopy.csv", csv)
            return FakeResponse(buffer.getvalue())

    monkeypatch.setattr(nse_bhavcopy.httpx, "Client", MissingIdentityClient)

    result = nse_bhavcopy.fetch_nse_bhavcopy(date(2026, 12, 11))

    assert result.select("series").item() == "EQ"
    assert result.select("isin").item() is None
    assert result.select("exchange_instrument_id").item() is None
