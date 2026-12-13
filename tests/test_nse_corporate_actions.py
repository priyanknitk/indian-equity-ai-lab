from datetime import date
from decimal import Decimal

from indian_equity_ai.ingestion.nse_corporate_actions import (
    read_nse_corporate_actions_csv,
    write_canonical_corporate_actions_csv,
)
from indian_equity_ai.reference.corporate_actions import read_corporate_actions_csv


def test_imports_nse_equity_export_and_classifies_purpose(tmp_path):
    source = tmp_path / "nse.csv"
    source.write_text(
        "SYMBOL,COMPANY NAME,SERIES,PURPOSE,FACE VALUE,EX-DATE,RECORD DATE,"
        "BOOK CLOSURE START DATE,BOOK CLOSURE END DATE\n"
        "ANLON,Anlon Technology Solutions Limited,SM,BONUS 2:5,10,02-Nov-2026,"
        "02-Nov-2026,-,-\n"
        "BNAGROCHEM,BN Agrochem Limited,EQ,Face Value Split (Sub-Division) - "
        "From Rs 10/- Per Share To Re 1/- Per Share,10,16-Nov-2026,16-Nov-2026,-,-\n"
        "SCI,Shipping Corporation Of India Limited,EQ,Interim Dividend - "
        "Rs 4 Per Share,10,16-Nov-2026,16-Nov-2026,-,-\n",
        encoding="utf-8",
    )

    result = read_nse_corporate_actions_csv(
        source, retrieved_on=date(2026, 12, 13)
    )

    assert result.skipped_rows == 0
    assert result.duplicate_rows == 0
    assert [event.action_type for event in result.actions] == [
        "bonus", "split", "dividend"
    ]
    assert result.actions[0].shares_per_old_share == Decimal(14) / Decimal(10)
    assert result.actions[1].shares_per_old_share == Decimal(10)
    assert result.actions[2].cash_amount == Decimal(4)
    assert "BONUS 2:5" == result.actions[0].purpose
    assert [event.series for event in result.actions] == ["SM", "EQ", "EQ"]


def test_import_deduplicates_and_skips_missing_ex_date(tmp_path):
    source = tmp_path / "nse.csv"
    source.write_text(
        "Symbol,Purpose,Ex-Date,Record Date\n"
        "ABC,BONUS 1:1,01-Jan-2025,01-Jan-2025\n"
        "ABC,BONUS 1:1,01-Jan-2025,01-Jan-2025\n"
        "XYZ,Dividend - Rs 2 Per Share,-,01-Jan-2025\n",
        encoding="utf-8",
    )

    result = read_nse_corporate_actions_csv(source)

    assert len(result.actions) == 1
    assert result.duplicate_rows == 1
    assert result.skipped_rows == 1
    assert result.warnings


def test_import_supports_excel_serial_dates(tmp_path):
    source = tmp_path / "nse.csv"
    source.write_text(
        "Symbol,Purpose,Ex-Date,Record Date\n"
        "ABC,Dividend - Rs 2 Per Share,41005,41005\n",
        encoding="utf-8",
    )

    result = read_nse_corporate_actions_csv(source)

    assert result.actions[0].ex_date == date(2012, 4, 6)


def test_canonical_output_can_be_read_by_existing_model(tmp_path):
    source = tmp_path / "nse.csv"
    source.write_text(
        "Symbol,Purpose,Ex-Date,Record Date\n"
        "ABC,BONUS 1:1,01-Jan-2025,01-Jan-2025\n",
        encoding="utf-8",
    )
    result = read_nse_corporate_actions_csv(source)
    output = tmp_path / "normalized" / "actions.csv"

    write_canonical_corporate_actions_csv(result.actions, output)
    loaded = read_corporate_actions_csv(output)

    assert len(loaded) == 1
    assert loaded[0].shares_per_old_share == Decimal(2)
    assert loaded[0].retrieved_on == date.today()
    assert loaded[0].series is None


def test_event_id_is_stable_across_download_dates(tmp_path):
    source = tmp_path / "nse.csv"
    source.write_text(
        "Symbol,Purpose,Ex-Date,Record Date\n"
        "ABC,BONUS 1:1,01-Jan-2025,01-Jan-2025\n",
        encoding="utf-8",
    )
    first = read_nse_corporate_actions_csv(source, retrieved_on=date(2025, 1, 2))
    second = read_nse_corporate_actions_csv(source, retrieved_on=date(2025, 1, 3))
    assert first.actions[0].event_id == second.actions[0].event_id
    assert first.actions[0].retrieved_on != second.actions[0].retrieved_on


def test_classifies_interest_and_buyback_purpose_variants(tmp_path):
    source = tmp_path / "nse.csv"
    source.write_text(
        "Symbol,Purpose,Ex-Date,Record Date\n"
        "ABC,Interest Payment,01-Jan-2025,01-Jan-2025\n"
        "DEF,Buyback,02-Jan-2025,02-Jan-2025\n"
        "GHI,Buy Back,03-Jan-2025,03-Jan-2025\n"
        "JKL,Buy-Back,04-Jan-2025,04-Jan-2025\n"
        "MNO,Demerger,05-Jan-2025,05-Jan-2025\n",
        encoding="utf-8",
    )

    result = read_nse_corporate_actions_csv(source)

    assert [event.action_type for event in result.actions] == [
        "interest", "buyback", "buyback", "buyback", "other"
    ]
    assert result.skipped_rows == 0
    assert result.duplicate_rows == 0
