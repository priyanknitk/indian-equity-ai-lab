import hashlib
import io
import json
import zipfile
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from indian_equity_ai.ingestion import nse_cm


def _zip_csv(path: Path, text: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("bhavcopy.csv", text)
    return path


def _archive(path: Path, trading_date: date, generation: str) -> nse_cm.NseCmArchive:
    return nse_cm.NseCmArchive(
        path=path,
        trading_date=trading_date,
        source_generation=generation,
        source_url=f"https://example.test/{path.name}",
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        retrieved_at_utc="2026-12-13T00:00:00+00:00",
    )


def _legacy_csv(with_isin: bool, rows: list[str]) -> str:
    identity = ",TOTALTRADES,ISIN" if with_isin else ""
    header = (
        "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,"
        f"TOTTRDQTY,TOTTRDVAL,TIMESTAMP{identity},\n"
    )
    return header + "\n".join(rows) + "\n"


def _udiff_csv(rows: list[str]) -> str:
    header = (
        "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,"
        "FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,"
        "SttlmPric,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty\n"
    )
    return header + "\n".join(rows) + "\n"


def test_detects_schema_generation_from_headers():
    assert nse_cm.detect_nse_cm_generation([
        "SYMBOL", "SERIES", "OPEN", "HIGH", "LOW", "CLOSE",
        "TOTTRDQTY", "TIMESTAMP",
    ]) == "legacy_v1"
    assert nse_cm.detect_nse_cm_generation([
        "SYMBOL", "SERIES", "OPEN", "HIGH", "LOW", "CLOSE",
        "TOTTRDQTY", "TIMESTAMP", "TOTALTRADES", "ISIN",
    ]) == "legacy_v2"
    assert nse_cm.detect_nse_cm_generation([
        "TradDt", "TckrSymb", "SctySrs", "OpnPric", "HghPric", "LwPric",
        "ClsPric", "TtlTradgVol",
    ]) == "udiff_v1"


def test_nse_cm_source_url_matches_legacy_and_udiff_patterns():
    generation, legacy = nse_cm.nse_cm_source_for_date(date(2024, 7, 5))
    assert generation == "legacy_auto"
    assert legacy.endswith("/2024/JUL/cm05JUL2024bhav.csv.zip")
    generation, udiff = nse_cm.nse_cm_source_for_date(date(2024, 7, 8))
    assert generation == "udiff_v1"
    assert udiff.endswith("/BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip")


def test_parse_legacy_v1_preserves_missing_identity_as_null(tmp_path):
    day = date(2011, 1, 3)
    source = _zip_csv(
        tmp_path / "legacy.zip",
        _legacy_csv(
            False,
            ["RELIANCE,EQ,100,110,90,105,104,99,1000,105000,03-JAN-2011,"],
        ),
    )

    frame, summary = nse_cm.parse_nse_cm_archive(
        _archive(source, day, "legacy_auto")
    )

    assert summary["source_generation"] == "legacy_v1"
    assert summary["raw_rows"] == 1
    assert frame.height == 1
    row = frame.row(0, named=True)
    assert row["date"] == day
    assert row["series"] == "EQ"
    assert row["isin"] is None
    assert row["exchange_instrument_id"] is None
    assert row["source_generation"] == "legacy_v1"
    assert row["validation_status"] == "ok"


def test_parse_legacy_two_digit_year(tmp_path):
    day = date(2020, 7, 13)
    source = _zip_csv(
        tmp_path / "legacy-two-digit-year.zip",
        _legacy_csv(
            True,
            ["ABC,EQ,10,11,9,10.5,10.4,10,100,1050,13-Jul-20,5,INE000A01001,"],
        ),
    )

    frame, summary = nse_cm.parse_nse_cm_archive(
        _archive(source, day, "legacy_auto")
    )

    assert summary["raw_rows"] == 1
    assert frame["date"].item() == day
    assert frame["validation_status"].item() == "ok"


def test_parse_legacy_v2_and_udiff_preserve_all_series(tmp_path):
    legacy_day = date(2024, 7, 5)
    legacy = _zip_csv(
        tmp_path / "legacy-v2.zip",
        _legacy_csv(
            True,
            [
                "ABC,SM,10,11,9,10.5,10.4,10,100,1050,05-JUL-2024,5,INE000A01001,",
                "ABC,ST,9,10,8,9.5,9.4,9,50,475,05-JUL-2024,3,INE000A01001,",
            ],
        ),
    )
    legacy_frame, _ = nse_cm.parse_nse_cm_archive(
        _archive(legacy, legacy_day, "legacy_auto")
    )
    assert set(legacy_frame["series"].to_list()) == {"SM", "ST"}
    assert legacy_frame["isin"].to_list() == ["INE000A01001"] * 2

    udiff_day = date(2024, 7, 8)
    udiff = _zip_csv(
        tmp_path / "udiff.zip",
        _udiff_csv([
            ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1\n"),
            ("2024-07-08,2024-07-08,CM,NSE,STK,1002,INE000A01001,ABC,BE,"
            "ABC LTD,9,10,8,9.5,9.4,9,9.5,50,475,3,F1,1\n"),
            ("2024-07-08,2024-07-08,CM,NSE,STK,1003,INE000A01001,ABC,T0,"
            "ABC LTD,11,12,10,11.5,11.4,11,11.5,20,230,2,F1,1\n"),
        ]),
    )
    udiff_frame, summary = nse_cm.parse_nse_cm_archive(
        _archive(udiff, udiff_day, "udiff_v1")
    )
    assert summary["source_generation"] == "udiff_v1"
    assert set(udiff_frame["series"].to_list()) == {"EQ", "BE", "T0"}
    assert set(udiff_frame["exchange_instrument_id"].to_list()) == {"1001", "1002", "1003"}
    assert udiff_frame["session_id"].to_list() == ["EQ".replace("EQ", "F1")] * 3


def test_blank_last_price_is_valid_but_malformed_last_price_warns(tmp_path):
    day = date(2024, 7, 8)
    source = _zip_csv(
        tmp_path / "optional-last.zip",
        _udiff_csv(
            [
                (
                    "2024-07-08,2024-07-08,CM,NSE,STK,1001,"
                    "INE000A01001,BLANK,NT,BLANK BOND,10,11,9,10.5,,10,"
                    "10.5,100,1050,5,F1,1\n"
                ),
                (
                    "2024-07-08,2024-07-08,CM,NSE,STK,1002,"
                    "INE000A01002,BAD,BAD BOND,NT,10,11,9,10.5,not-a-price,"
                    "10,10.5,100,1050,5,F1,1\n"
                ),
            ]
        ),
    )

    frame, summary = nse_cm.parse_nse_cm_archive(
        _archive(source, day, "udiff_v1")
    )

    blank = frame.filter(pl.col("symbol") == "BLANK").row(0, named=True)
    malformed = frame.filter(pl.col("symbol") == "BAD").row(0, named=True)
    assert blank["last"] is None
    assert blank["validation_status"] == "ok"
    assert blank["validation_warnings"] == ""
    assert malformed["last"] is None
    assert malformed["validation_status"] == "warning"
    assert malformed["validation_warnings"] == "invalid last"
    assert summary["warning_rows"] == 1


def test_exact_duplicates_are_removed_but_conflicting_rows_are_retained(tmp_path):
    day = date(2026, 12, 11)
    source = _zip_csv(
        tmp_path / "duplicates.zip",
        _udiff_csv([
            ("2026-12-11,2026-12-11,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1\n"),
            ("2026-12-11,2026-12-11,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1\n"),
            ("2026-12-11,2026-12-11,CM,NSE,STK,1001,INE000A01001,ABC,BE,"
            "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1\n"),
            ("2026-12-11,2026-12-11,CM,NSE,STK,1001,INE000A01001,ABC,BE,"
            "ABC LTD,11,12,10,11.5,11.4,11,11.5,101,1166,6,F1,1\n"),
        ]),
    )

    frame, summary = nse_cm.parse_nse_cm_archive(
        _archive(source, day, "udiff_v1")
    )

    assert summary["duplicate_rows"] == 1
    assert summary["conflict_keys"] == 1
    assert summary["conflict_rows"] == 2
    assert frame.height == 3
    assert frame.filter(
        (pl.col("series") == "BE") & (pl.col("validation_status") == "conflict")
    ).height == 2


def test_writes_date_partitioned_dataset_and_is_idempotent(tmp_path):
    day = date(2024, 7, 8)
    source = _zip_csv(
        tmp_path / "udiff.zip",
        _udiff_csv([
            ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1\n"),
            ("2024-07-08,2024-07-08,CM,NSE,STK,1002,INE000A01001,ABC,BE,"
            "ABC LTD,9,10,8,9.5,9.4,9,9.5,50,475,3,F1,1\n"),
        ]),
    )
    archive = _archive(source, day, "udiff_v1")
    frame, summary = nse_cm.parse_nse_cm_archive(archive)
    data_root = tmp_path / "raw"

    target, written = nse_cm.write_nse_cm_daily_dataset(
        frame, archive, summary, data_root
    )
    second_target, second_written = nse_cm.write_nse_cm_daily_dataset(
        frame, archive, summary, data_root
    )

    assert written is True
    assert second_written is False
    assert target == second_target
    assert target == (
        data_root / "provider=nse_cm_all_series" / "interval=1d"
        / "year=2024" / "date=2024-07-08.parquet"
    )
    stored = pl.read_parquet(target)
    assert stored.height == 2
    assert set(stored["series"].to_list()) == {"EQ", "BE"}
    manifest = json.loads(target.with_suffix(".manifest.json").read_text())
    assert manifest["source_archive_sha256"] == archive.sha256
    assert manifest["rows"] == 2


def test_daily_dataset_rejects_a_different_source_revision(tmp_path):
    day = date(2024, 7, 8)
    first = _zip_csv(
        tmp_path / "first.zip",
        _udiff_csv([
            ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1")
        ]),
    )
    first_archive = _archive(first, day, "udiff_v1")
    first_frame, first_summary = nse_cm.parse_nse_cm_archive(first_archive)
    nse_cm.write_nse_cm_daily_dataset(
        first_frame, first_archive, first_summary, tmp_path / "raw"
    )

    revised = _zip_csv(
        tmp_path / "revised.zip",
        _udiff_csv([
            ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,11,12,10,11.5,11.4,11,11.5,101,1166,6,F1,1")
        ]),
    )
    revised_archive = _archive(revised, day, "udiff_v1")
    revised_frame, revised_summary = nse_cm.parse_nse_cm_archive(revised_archive)

    with pytest.raises(nse_cm.NseCmArchiveError, match="different archive"):
        nse_cm.write_nse_cm_daily_dataset(
            revised_frame, revised_archive, revised_summary, tmp_path / "raw"
        )


def test_strict_mode_rejects_conflicts(tmp_path):
    day = date(2024, 7, 8)
    source = _zip_csv(
        tmp_path / "conflict.zip",
        _udiff_csv([
            ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1\n"),
            ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,11,12,10,11.5,11.4,11,11.5,101,1166,6,F1,1\n"),
        ]),
    )
    archive = _archive(source, day, "udiff_v1")
    frame, summary = nse_cm.parse_nse_cm_archive(archive)

    with pytest.raises(nse_cm.NseCmArchiveError, match="conflicts"):
        nse_cm.write_nse_cm_daily_dataset(
            frame, archive, summary, tmp_path / "raw", strict=True
        )


def test_local_archive_reuse_detects_changed_bytes(tmp_path):
    incoming_dir = tmp_path / "incoming-a"
    incoming_dir.mkdir()
    first = _zip_csv(
        incoming_dir / "same-name.zip",
        _udiff_csv([
            ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1\n")
        ]),
    )
    nse_cm.retain_local_nse_cm_archive(
        first, date(2024, 7, 8), tmp_path / "archive"
    )

    changed_dir = tmp_path / "incoming-b"
    changed_dir.mkdir()
    changed = _zip_csv(
        changed_dir / "same-name.zip",
        _udiff_csv([
            ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
            "ABC LTD,12,13,11,12.5,12.4,12,12.5,200,2500,7,F1,1\n")
        ]),
    )
    with pytest.raises(nse_cm.NseCmArchiveError, match="different SHA-256"):
        nse_cm.retain_local_nse_cm_archive(
            changed, date(2024, 7, 8), tmp_path / "archive"
        )


def test_wrong_date_rows_are_counted_and_strict_mode_rejects(tmp_path):
    source = _zip_csv(
        tmp_path / "wrong-date.zip",
        _legacy_csv(
            False,
            ["ABC,EQ,10,11,9,10.5,10.4,10,100,1050,05-JAN-2025,"],
        ),
    )
    archive = _archive(source, date(2025, 1, 3), "legacy_auto")

    with pytest.raises(nse_cm.NseCmArchiveError, match="no rows"):
        nse_cm.parse_nse_cm_archive(archive)


def test_mixed_wrong_date_rows_are_rejected_in_strict_storage(tmp_path):
    source = _zip_csv(
        tmp_path / "mixed-date.zip",
        _legacy_csv(
            False,
            [
                "ABC,EQ,10,11,9,10.5,10.4,10,100,1050,03-JAN-2025,",
                "ABC,EQ,10,11,9,10.5,10.4,10,100,1050,05-JAN-2025,",
            ],
        ),
    )
    archive = _archive(source, date(2025, 1, 3), "legacy_auto")
    frame, summary = nse_cm.parse_nse_cm_archive(archive)
    assert summary["wrong_date_rows"] == 1

    with pytest.raises(nse_cm.NseCmArchiveError, match="wrong-date rows"):
        nse_cm.write_nse_cm_daily_dataset(
            frame, archive, summary, tmp_path / "raw", strict=True
        )


def test_forced_schema_rejects_wrong_header_generation(tmp_path):
    source = _zip_csv(
        tmp_path / "forced.zip",
        _legacy_csv(
            True,
            ["ABC,EQ,10,11,9,10.5,10.4,10,100,1050,05-JUL-2024,5,INE000A01001,"],
        ),
    )
    archive = _archive(source, date(2024, 7, 5), "legacy_v1")

    with pytest.raises(nse_cm.NseCmArchiveError, match="Expected legacy-v1"):
        nse_cm.parse_nse_cm_archive(archive)


def test_refresh_detects_changed_remote_archive_without_overwrite(
    monkeypatch, tmp_path
):
    first_content = io.BytesIO()
    with zipfile.ZipFile(first_content, "w") as archive:
        archive.writestr(
            "bhavcopy.csv",
            _udiff_csv([
                ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
                "ABC LTD,10,11,9,10.5,10.4,10,10.5,100,1050,5,F1,1")
            ]),
        )
    changed_content = io.BytesIO()
    with zipfile.ZipFile(changed_content, "w") as archive:
        archive.writestr(
            "bhavcopy.csv",
            _udiff_csv([
                ("2024-07-08,2024-07-08,CM,NSE,STK,1001,INE000A01001,ABC,EQ,"
                "ABC LTD,12,13,11,12.5,12.4,12,12.5,200,2500,7,F1,1")
            ]),
        )

    class FakeResponse:
        status_code = 200

        def __init__(self, content):
            self.content = content

        def raise_for_status(self):
            return None

    class FakeClient:
        current = first_content.getvalue()

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url):
            return FakeResponse(type(self).current)

    monkeypatch.setattr(nse_cm.httpx, "Client", FakeClient)
    archive = nse_cm.download_nse_cm_archive(
        date(2024, 7, 8), tmp_path / "archive"
    )
    original = archive.path.read_bytes()
    FakeClient.current = changed_content.getvalue()

    with pytest.raises(nse_cm.NseCmArchiveError, match="republished"):
        nse_cm.download_nse_cm_archive(
            date(2024, 7, 8), tmp_path / "archive", refresh=True
        )
    assert archive.path.read_bytes() == original


def test_range_marks_missing_dates_without_success_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(
        nse_cm,
        "ingest_nse_cm_date",
        lambda day, *args, **kwargs: (
            (_ for _ in ()).throw(nse_cm.NseCmFileNotFound("no file"))
            if day == date(2026, 11, 9)
            else nse_cm.NseCmIngestResult(
                day, "unchanged", None, None, "udiff_v1", 1, 1, 0, 0, 0, []
            )
        ),
    )

    result = nse_cm.ingest_nse_cm_range(
        date(2026, 11, 8),
        date(2026, 11, 10),
        tmp_path / "archive",
        tmp_path / "raw",
        scan_all_dates=True,
    )

    assert [item.status for item in result.results] == [
        "unchanged", "not_published", "unchanged"
    ]
