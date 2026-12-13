# ruff: noqa: I001
from datetime import UTC, date, datetime

import pytest

from indian_equity_ai.ingestion.nse_mii_coverage import (
    build_nse_mii_corporate_action_coverage,
    import_nse_mii_snapshot_manifest,
    read_mii_snapshot_manifest,
    write_mii_snapshot_manifest_summary,
    write_nse_mii_coverage_csv,
    write_nse_mii_coverage_summary,
)
from indian_equity_ai.reference.corporate_actions import CorporateAction
from indian_equity_ai.reference.security_identity import (
    IdentityObservation,
    read_identity_observations_csv,
    read_security_status_observations_csv,
    write_identity_observations_csv,
    write_security_status_observations_csv,
)


MII_HEADER = (
    "FinInstrmId,TckrSymb,SctySrs,FinInstrmNm,ISIN,NewBrdLotQty,"
    "SctyTp,ListgDt,RmvlDt,RadmssnDt,SctyStsNrmlMkt,"
    "ElgbltyNrmlMkt,DelFlg\n"
)


def _mii_file(path, symbol="AAA", series="EQ", isin="INE000A01001"):
    path.write_text(
        MII_HEADER
        + f"1001,{symbol},{series},{symbol} LIMITED,{isin},1,0,"
        "864604800,0,0,2,1,N\n",
        encoding="utf-8",
    )
    return path


def _action(day, symbol="AAA", series="EQ", isin=None):
    return CorporateAction(
        symbol=symbol,
        series=series,
        isin=isin,
        action_type="dividend",
        ex_date=day,
        source="NSE corporate actions",
    )


def _observation(day, symbol="AAA", series="EQ", isin="INE000A01001"):
    return IdentityObservation(
        observation_date=day,
        exchange="NSE",
        segment="CM",
        symbol=symbol,
        series=series,
        isin=isin,
        exchange_instrument_id="1001",
        source="NSE CM MII Security File",
        source_url="https://www.nseindia.com/all-reports",
        retrieved_at=datetime(2026, 12, 13, tzinfo=UTC),
    )


def test_mii_manifest_requires_explicit_dates_and_resolves_relative_paths(tmp_path):
    _mii_file(tmp_path / "mii-2024.csv")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "file_path,observation_date,source_url\n"
        "mii-2024.csv,2024-02-05,https://example.test/2024\n",
        encoding="utf-8",
    )

    entries = read_mii_snapshot_manifest(manifest)

    assert len(entries) == 1
    assert entries[0].path == tmp_path / "mii-2024.csv"
    assert entries[0].observation_date == date(2024, 2, 5)
    assert entries[0].source_url == "https://example.test/2024"


def test_mii_manifest_rejects_duplicate_dates_and_missing_files(tmp_path):
    (tmp_path / "one.csv").write_text("placeholder", encoding="utf-8")
    (tmp_path / "two.csv").write_text("placeholder", encoding="utf-8")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "file_path,observation_date\n"
        "one.csv,2024-02-05\n"
        "two.csv,2024-02-05\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate date"):
        read_mii_snapshot_manifest(manifest)

    manifest.write_text(
        "file_path,observation_date\nmissing.csv,2024-02-05\n",
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError, match="file not found"):
        read_mii_snapshot_manifest(manifest)


def test_batch_mii_import_preserves_each_snapshot_date_and_provenance(tmp_path):
    _mii_file(tmp_path / "mii-2024.csv")
    _mii_file(tmp_path / "mii-2025.csv", symbol="BBB", isin="INE000B01001")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "file_path,observation_date,source_url\n"
        "mii-2024.csv,2024-02-05,https://example.test/2024\n"
        "mii-2025.csv,2025-02-05,https://example.test/2025\n",
        encoding="utf-8",
    )

    result = import_nse_mii_snapshot_manifest(
        manifest,
        retrieved_at=datetime(2026, 12, 13, tzinfo=UTC),
    )

    assert [item.observation_date for item in result.identity_observations] == [
        date(2024, 2, 5), date(2025, 2, 5)
    ]
    assert [item.symbol for item in result.identity_observations] == ["AAA", "BBB"]
    assert result.identity_observations[1].source_url == "https://example.test/2025"
    assert len(result.status_observations) == 2
    assert result.skipped_rows == 0
    assert len(result.snapshot_summaries) == 2


def test_batch_mii_import_outputs_round_trip_identity_and_status(tmp_path):
    _mii_file(tmp_path / "mii.csv")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "file_path,observation_date\nmii.csv,2024-02-05\n",
        encoding="utf-8",
    )
    result = import_nse_mii_snapshot_manifest(manifest)
    identity_path = tmp_path / "identity.csv"
    status_path = tmp_path / "status.csv"
    write_identity_observations_csv(result.identity_observations, identity_path)
    write_security_status_observations_csv(result.status_observations, status_path)

    assert read_identity_observations_csv(identity_path) == result.identity_observations
    assert read_security_status_observations_csv(status_path) == result.status_observations


def test_mii_coverage_distinguishes_exact_match_missing_date_and_missing_security():
    day = date(2025, 4, 10)
    actions = [
        _action(day, isin="INE000A01001"),
        _action(day, symbol="MISSING"),
        _action(date(2025, 4, 11)),
        _action(day, symbol="WRONGISIN", isin="INE999Z01099"),
        _action(day, series=None),
    ]
    observations = [
        _observation(day),
        _observation(day, symbol="WRONGISIN"),
        _observation(date(2025, 4, 10), symbol="OTHER"),
    ]

    rows, summary = build_nse_mii_corporate_action_coverage(actions, observations)

    assert [row["coverage_status"] for row in rows] == [
        "exact_symbol_series_match",
        "symbol_series_not_in_ex_date_snapshot",
        "no_mii_snapshot_on_ex_date",
        "isin_mismatch",
        "missing_action_series",
    ]
    assert summary["mii_snapshot_date_count"] == 1
    assert summary["corporate_action_ex_date_count"] == 2
    assert summary["corporate_action_ex_date_coverage_ratio"] == 0.5
    assert summary["exact_symbol_series_matches"] == 1
    assert summary["policy"]["resolution_modified"] is False


def test_mii_coverage_reports_conflicting_exact_date_rows():
    day = date(2025, 4, 10)
    rows, summary = build_nse_mii_corporate_action_coverage(
        [_action(day)],
        [
            _observation(day, isin="INE000A01001"),
            _observation(day, isin="INE999Z01099"),
        ],
    )

    assert rows[0]["coverage_status"] == "conflicting_mii_identity_observations"
    assert summary["coverage_status_counts"] == {
        "conflicting_mii_identity_observations": 1
    }


def test_current_mii_snapshot_does_not_cover_historical_action_date():
    rows, summary = build_nse_mii_corporate_action_coverage(
        [_action(date(2025, 9, 22))],
        [_observation(date(2026, 12, 11))],
    )

    assert rows[0]["coverage_status"] == "no_mii_snapshot_on_ex_date"
    assert summary["exact_symbol_series_matches"] == 0
    assert summary["corporate_action_ex_date_coverage_ratio"] == 0.0


def test_mii_import_and_coverage_summaries_are_written_as_json_and_csv(tmp_path):
    _mii_file(tmp_path / "mii.csv")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "file_path,observation_date\nmii.csv,2024-02-05\n",
        encoding="utf-8",
    )
    imported = import_nse_mii_snapshot_manifest(manifest)
    import_summary_path = tmp_path / "import" / "summary.json"
    write_mii_snapshot_manifest_summary(
        imported.snapshot_summaries,
        imported.skipped_rows,
        imported.duplicate_rows,
        imported.warnings,
        import_summary_path,
    )
    actions = [_action(date(2024, 2, 5))]
    rows, summary = build_nse_mii_corporate_action_coverage(
        actions, imported.identity_observations
    )
    coverage_csv = tmp_path / "coverage" / "actions.csv"
    coverage_json = tmp_path / "coverage" / "summary.json"
    write_nse_mii_coverage_csv(rows, coverage_csv)
    write_nse_mii_coverage_summary(summary, coverage_json)

    assert '"snapshot_count": 1' in import_summary_path.read_text(encoding="utf-8")
    assert "exact_symbol_series_match" in coverage_csv.read_text(encoding="utf-8")
    assert '"exact_symbol_series_matches": 1' in coverage_json.read_text(
        encoding="utf-8"
    )
