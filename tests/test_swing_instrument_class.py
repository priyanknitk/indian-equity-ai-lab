"""Tests for strict qualified instrument-class import and validation."""

import csv
import gzip
import json
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from indian_equity_ai.cli import app
from indian_equity_ai.reference.swing_instrument_class import (
    InstrumentClassValidationError,
    import_instrument_class_export,
    read_instrument_class_map,
    validate_instrument_class_csv,
)

AS_OF = date(2026, 1, 15)


def _write_status(root: Path) -> Path:
    path = root / "status.csv"
    path.write_text(
        "observation_date,exchange,segment,symbol,series,isin,exchange_instrument_id,"
        "instrument_name,normal_market_status,normal_market_eligibility,deletion_flag,"
        "source,source_url\n"
        "2026-01-15,NSE,CM,ALPHA,EQ,INE000000001,100001,ALPHA LTD,6,1,N,MII,fixture:mii\n"
        "2026-01-15,NSE,CM,BETAFUND,EQ,INE000000002,100002,BETA ETF,6,1,N,MII,fixture:mii\n"
        "2026-01-15,NSE,CM,GAMMA,EQ,INE000000003,100003,GAMMA LTD,6,1,N,MII,fixture:mii\n",
        encoding="utf-8",
    )
    return path


def _write_spec(root: Path, filename: str = "spec.json", **overrides) -> Path:
    spec = {
        "schema_version": 1,
        "source": "fixture:nse-licensed-refmaster-v1",
        "source_ref": "fixture:delivery-2026-01-15",
        "date_column": "TradeDt",
        "date_format": "%d-%b-%Y",
        "default_exchange": "NSE",
        "default_segment": "CM",
        "columns": {
            "isin": "ISINCode",
            "series": "SctySrs",
            "exchange_instrument_id": "InstrmId",
            "instrument_class": "SecClassCode",
            "exchange": None,
            "segment": None,
        },
        "class_map": {
            "EQ_ORD": "ordinary_share",
            "ETF_UNIT": "etf",
            "DVR_EQ": "dvr_share",
        },
    }
    spec.update(overrides)
    path = root / filename
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _write_vendor_csv(root: Path, rows: list[list[str]], *, compress: bool = False) -> Path:
    header = ["TradeDt", "ISINCode", "SctySrs", "InstrmId", "SecClassCode"]
    if compress:
        path = root / "vendor.csv.gz"
        with gzip.open(path, "wt", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)
        return path
    path = root / "vendor.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def test_import_authorized_export_csv_gz_and_complete_mii_coverage(tmp_path):
    status = _write_status(tmp_path)
    spec = _write_spec(tmp_path)
    vendor = _write_vendor_csv(
        tmp_path,
        [
            ["15-Jan-2026", "INE000000003", "EQ", "100003", "DVR_EQ"],
            ["15-Jan-2026", "INE000000001", "EQ", "100001", "EQ_ORD"],
            ["15-Jan-2026", "INE000000002", "EQ", "100002", "ETF_UNIT"],
            # Exact duplicate row is deduplicated and counted.
            ["15-Jan-2026", "INE000000001", "EQ", "100001", "EQ_ORD"],
        ],
        compress=True,
    )
    output = tmp_path / "canonical_classes.csv"
    report = import_instrument_class_export(
        vendor,
        spec,
        output,
        status_file=status,
        require_complete_coverage=True,
    )

    assert report.total_rows == 3
    assert report.eq_rows == 3
    assert report.duplicate_rows == 1
    assert report.eq_class_counts == {
        "dvr_share": 1,
        "etf": 1,
        "ordinary_share": 1,
    }
    assert report.complete_mii_coverage is True
    assert report.mii_coverage[0].missing_mii_members == 0

    mapping = read_instrument_class_map(output, AS_OF)
    assert mapping == {
        ("INE000000001", "100001"): "ordinary_share",
        ("INE000000002", "100002"): "etf",
        ("INE000000003", "100003"): "dvr_share",
    }

    # Validate-only succeeds on the generated strict CSV.
    validated = validate_instrument_class_csv(
        output, as_of=AS_OF, status_file=status, require_complete_coverage=True
    )
    assert validated.complete_mii_coverage is True


@pytest.mark.parametrize(
    "proxy_column",
    ["series", "SctySrs", "ISIN", "symbol", "TckrSymb", "FinInstrmNm", "SctyTpFlg"],
)
def test_rejects_prohibited_class_inference_proxy_columns(tmp_path, proxy_column):
    spec = _write_spec(
        tmp_path,
        columns={
            "isin": "ISINCode",
            "series": "SctySrs",
            "exchange_instrument_id": "InstrmId",
            "instrument_class": proxy_column,
            "exchange": None,
            "segment": None,
        },
    )
    vendor = _write_vendor_csv(
        tmp_path, [["15-Jan-2026", "INE000000001", "EQ", "100001", "EQ_ORD"]]
    )
    with pytest.raises(InstrumentClassValidationError, match="prohibited"):
        import_instrument_class_export(vendor, spec, tmp_path / "out.csv")


def test_fails_closed_on_unmapped_code_conflict_missing_date_and_incomplete_mii(tmp_path):
    status = _write_status(tmp_path)
    spec = _write_spec(tmp_path)

    # 1. Unmapped vendor code.
    unmapped = _write_vendor_csv(
        tmp_path, [["15-Jan-2026", "INE000000001", "EQ", "100001", "MYSTERY_CODE"]]
    )
    with pytest.raises(InstrumentClassValidationError, match="unmapped source instrument class"):
        import_instrument_class_export(unmapped, spec, tmp_path / "out1.csv")

    # 2. Conflicting classification on same identity.
    conflict = _write_vendor_csv(
        tmp_path,
        [
            ["15-Jan-2026", "INE000000001", "EQ", "100001", "EQ_ORD"],
            ["15-Jan-2026", "INE000000001", "EQ", "100001", "ETF_UNIT"],
        ],
    )
    with pytest.raises(InstrumentClassValidationError, match="conflicting instrument class"):
        import_instrument_class_export(conflict, spec, tmp_path / "out2.csv")

    # 3. Missing observation date when spec.date_column is null and --observation-date omitted.
    no_date_spec = _write_spec(
        tmp_path, filename="no-date-spec.json", date_column=None, date_format=None
    )
    with pytest.raises(InstrumentClassValidationError, match="observation-date"):
        import_instrument_class_export(conflict, no_date_spec, tmp_path / "out3.csv")

    # 4. Incomplete MII coverage fails closed and does not create output file.
    partial = _write_vendor_csv(
        tmp_path, [["15-Jan-2026", "INE000000001", "EQ", "100001", "EQ_ORD"]]
    )
    out4 = tmp_path / "out4.csv"
    with pytest.raises(InstrumentClassValidationError, match="Incomplete MII EQ"):
        import_instrument_class_export(
            partial,
            spec,
            out4,
            status_file=status,
            require_complete_coverage=True,
        )
    assert not out4.exists()


def test_cli_import_and_validate_instrument_class(tmp_path):
    status = _write_status(tmp_path)
    spec = _write_spec(tmp_path, date_column=None, date_format=None)
    vendor = _write_vendor_csv(
        tmp_path,
        [
            ["ignored", "INE000000001", "EQ", "100001", "EQ_ORD"],
            ["ignored", "INE000000002", "EQ", "100002", "ETF_UNIT"],
            ["ignored", "INE000000003", "EQ", "100003", "EQ_ORD"],
        ],
    )
    out = tmp_path / "classes.csv"
    rep = tmp_path / "report.json"
    runner = CliRunner()

    run = runner.invoke(app, [
        "swing", "import-instrument-class",
        "--input", str(vendor),
        "--spec", str(spec),
        "--observation-date", AS_OF.isoformat(),
        "--status-observations", str(status),
        "--require-complete-coverage",
        "--output-file", str(out),
        "--report-file", str(rep),
    ])
    assert run.exit_code == 0, run.output
    assert "ordinary_share=2" in run.output
    assert json.loads(rep.read_text(encoding="utf-8"))["complete_mii_coverage"] is True

    # Validate-only succeeds via CLI.
    val = runner.invoke(app, [
        "swing", "import-instrument-class",
        "--input", str(out),
        "--observation-date", AS_OF.isoformat(),
        "--status-observations", str(status),
        "--require-complete-coverage",
        "--validate-only",
    ])
    assert val.exit_code == 0, val.output

    # Refuses to overwrite existing output file.
    dup = runner.invoke(app, [
        "swing", "import-instrument-class",
        "--input", str(vendor),
        "--spec", str(spec),
        "--observation-date", AS_OF.isoformat(),
        "--output-file", str(out),
    ])
    assert dup.exit_code == 1
