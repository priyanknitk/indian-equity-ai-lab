import csv
import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

from indian_equity_ai.ingestion.nse_corporate_actions import (
    write_canonical_corporate_actions_csv,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    CorporateActionIdentityResolution,
    write_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_actions import CorporateAction
from indian_equity_ai.reference.research_inputs import (
    ResearchInputPreflightError,
    build_eq_research_inputs,
    read_expected_session_dates,
)

STATUS_FIELDS = [
    "observation_date", "exchange", "segment", "symbol", "series", "isin",
    "exchange_instrument_id", "instrument_name", "listing_date", "removal_date",
    "readmission_date", "normal_market_status", "normal_market_eligibility",
    "deletion_flag", "security_type", "source", "source_url", "retrieved_at",
]


def _write_status(path: Path, days: list[date]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=STATUS_FIELDS)
        writer.writeheader()
        for day in days:
            writer.writerow({
                "observation_date": day.isoformat(),
                "exchange": "NSE",
                "segment": "CM",
                "symbol": "ABC",
                "series": "EQ",
                "isin": "INE000A01000",
                "exchange_instrument_id": "1001",
                "instrument_name": "ABC LTD",
                "normal_market_status": "6",
                "normal_market_eligibility": "1",
                "deletion_flag": "N",
                "source": "NSE CM MII Security File",
                "source_url": "snapshot://mii",
            })
    return path


def _market_row(day: date, close: float, row_number: int = 2) -> dict:
    return {
        "date": day,
        "business_date": day,
        "exchange": "NSE",
        "segment": "CM",
        "symbol": "ABC",
        "series": "EQ",
        "isin": "INE000A01000",
        "exchange_instrument_id": "1001",
        "instrument_type": "STK",
        "session_id": "F1",
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 1000,
        "turnover": close * 1000,
        "trades": 10,
        "source_file": f"bhav-{day}.csv.zip",
        "source_archive_sha256": f"archive-{day}",
        "source_row_number": row_number,
        "source_row_sha256": f"row-{day}-{row_number}",
    }


def _write_market(raw: Path, day: date, rows: list[dict]) -> Path:
    path = (
        raw / "provider=nse_cm_all_series" / "interval=1d"
        / f"year={day.year}" / f"date={day.isoformat()}.parquet"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema_overrides={
        "date": pl.Date,
        "business_date": pl.Date,
        "exchange_instrument_id": pl.String,
        "source_row_number": pl.Int64,
        "volume": pl.Int64,
        "trades": pl.Int64,
    }).write_parquet(path)
    path.with_suffix(".manifest.json").write_text(json.dumps({
        "target_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "trading_date": day.isoformat(),
    }, indent=2, sort_keys=True) + "\n")
    return path


def _action() -> CorporateAction:
    return CorporateAction(
        symbol="ABC",
        series="EQ",
        isin="INE000A01000",
        action_type="split",
        ex_date=date(2025, 1, 2),
        source="NSE",
        shares_per_old_share=Decimal(2),
    )


def _write_actions(
    root: Path,
    action: CorporateAction,
    resolved: bool = True,
) -> tuple[Path, Path]:
    actions = root / "actions.csv"
    resolutions = root / "resolutions.csv"
    write_canonical_corporate_actions_csv([action], actions)
    write_corporate_action_resolution_csv([
        CorporateActionIdentityResolution(
            event_id=action.event_id,
            symbol=action.symbol,
            resolved_symbol=action.symbol,
            series=action.series or "EQ",
            isin=action.isin or "",
            action_type=action.action_type,
            ex_date=action.ex_date,
            resolution_status=(
                "resolved_from_exact_identity_observation"
                if resolved
                else "unresolved_no_exact_date_identity_evidence"
            ),
            reason="synthetic exact identity evidence",
        )
    ], resolutions)
    return actions, resolutions


def _inputs(
    tmp_path: Path,
    status_days: list[date] | None = None,
    market_days: tuple[date, date] = (date(2025, 1, 1), date(2025, 1, 2)),
    resolved: bool = True,
):
    status = _write_status(
        tmp_path / "statuses.csv",
        status_days if status_days is not None else [market_days[0]],
    )
    raw = tmp_path / "raw"
    sources = [
        _write_market(raw, market_days[0], [_market_row(market_days[0], 100.0)]),
        _write_market(raw, market_days[1], [_market_row(market_days[1], 50.0)]),
    ]
    actions, resolutions = _write_actions(tmp_path, _action(), resolved=resolved)
    return status, actions, resolutions, raw, sources


def test_build_eq_panel_uses_exact_pit_identity_and_resolved_action(tmp_path):
    status, actions, resolutions, raw, sources = _inputs(tmp_path)
    before = [hashlib.sha256(path.read_bytes()).hexdigest() for path in sources]

    result = build_eq_research_inputs(
        status,
        actions,
        resolutions,
        raw,
        tmp_path / "output",
        date(2025, 1, 1),
        date(2025, 1, 1),
    )

    assert result.rows.height == 1
    row = result.rows.row(0, named=True)
    assert row["decision_date"] == date(2025, 1, 1)
    assert row["date"] == date(2025, 1, 2)
    assert row["symbol"] == "ABC"
    assert row["isin"] == "INE000A01000"
    assert row["adjustment_factor"] == 1.0
    assert row["adjusted_close"] == 50.0
    assert result.rows.select(pl.struct(["date", "isin", "series"]).n_unique()).item() == 1
    assert result.summary["conflict_counts"]["universe_membership"] == 0
    assert result.summary["action_counts"]["unresolved_actions"] == 0
    assert [hashlib.sha256(path.read_bytes()).hexdigest() for path in sources] == before
    stored_summary = json.loads((tmp_path / "output" / "summary.json").read_text())
    assert stored_summary["source_partitions"][0]["manifest_present"] is True
    assert stored_summary["policy"]["provider_mixing"] is False


def test_adjustment_uses_backward_factor_without_mutating_raw_prices(tmp_path):
    status, actions, resolutions, raw, _ = _inputs(
        tmp_path,
        status_days=[date(2024, 12, 31), date(2025, 1, 1)],
        market_days=(date(2024, 12, 31), date(2025, 1, 1)),
    )
    _write_market(raw, date(2025, 1, 2), [_market_row(date(2025, 1, 2), 50.0)])

    result = build_eq_research_inputs(
        status,
        actions,
        resolutions,
        raw,
        tmp_path / "output",
        date(2024, 12, 31),
        date(2025, 1, 1),
    )

    row = result.rows.row(0, named=True)
    assert row["date"] == date(2025, 1, 1)
    assert row["close"] == 50.0
    assert row["adjustment_factor"] == 0.5
    assert row["adjusted_close"] == 25.0


def test_missing_exact_mii_evidence_fails_before_writing(tmp_path):
    status, actions, resolutions, raw, _ = _inputs(tmp_path, status_days=[])

    with pytest.raises(ResearchInputPreflightError, match="exact point-in-time MII"):
        build_eq_research_inputs(
            status, actions, resolutions, raw, tmp_path / "output",
            date(2025, 1, 1), date(2025, 1, 1),
        )

    assert not (tmp_path / "output").exists()


def test_missing_expected_partition_fails(tmp_path):
    status, actions, resolutions, raw, _ = _inputs(tmp_path)

    with pytest.raises(ResearchInputPreflightError, match="Missing required"):
        build_eq_research_inputs(
            status, actions, resolutions, raw, tmp_path / "output",
            date(2025, 1, 1), date(2025, 1, 4),
            expected_session_dates=[date(2025, 1, 2), date(2025, 1, 4)],
        )


def test_ambiguous_raw_date_isin_series_rows_are_rejected(tmp_path):
    status, actions, resolutions, raw, _ = _inputs(tmp_path)
    _write_market(
        raw,
        date(2025, 1, 2),
        [
            _market_row(date(2025, 1, 2), 50.0, row_number=2),
            _market_row(date(2025, 1, 2), 50.0, row_number=3),
        ],
    )

    with pytest.raises(ResearchInputPreflightError, match="Ambiguous raw"):
        build_eq_research_inputs(
            status, actions, resolutions, raw, tmp_path / "output",
            date(2025, 1, 1), date(2025, 1, 1),
        )


def test_unresolved_action_is_excluded_without_identity_bridging(tmp_path):
    status, actions, resolutions, raw, _ = _inputs(tmp_path, resolved=False)

    result = build_eq_research_inputs(
        status, actions, resolutions, raw, tmp_path / "output",
        date(2025, 1, 1), date(2025, 1, 1),
    )

    assert result.rows["adjustment_factor"].to_list() == [1.0]
    assert result.summary["action_counts"]["unresolved_actions"] == 1
    assert len(result.summary["unresolved_action_ids"]) == 1


def test_expected_session_dates_parser_accepts_lines_and_csv(tmp_path):
    lines = tmp_path / "sessions.txt"
    lines.write_text("# sessions\n2025-01-02\n2025-01-01\n")
    csv_path = tmp_path / "sessions.csv"
    csv_path.write_text("date\n2025-01-02\n2025-01-01\n")

    expected = [date(2025, 1, 1), date(2025, 1, 2)]
    assert read_expected_session_dates(lines) == expected
    assert read_expected_session_dates(csv_path) == expected


def test_repeat_build_is_deterministic(tmp_path):
    status, actions, resolutions, raw, _ = _inputs(tmp_path)
    output = tmp_path / "output"
    first = build_eq_research_inputs(
        status, actions, resolutions, raw, output,
        date(2025, 1, 1), date(2025, 1, 1),
    )
    first_hash = hashlib.sha256(first.output_path.read_bytes()).hexdigest()

    second = build_eq_research_inputs(
        status, actions, resolutions, raw, output,
        date(2025, 1, 1), date(2025, 1, 1), overwrite=True,
    )
    second_hash = hashlib.sha256(second.output_path.read_bytes()).hexdigest()

    assert first_hash == second_hash
