import csv
import hashlib
import json
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from indian_equity_ai.reference.point_in_time_universe import (
    UniversePolicy,
    build_point_in_time_universe,
    write_universe_summary,
)

STATUS_FIELDS = [
    "observation_date", "exchange", "segment", "symbol", "series", "isin",
    "exchange_instrument_id", "instrument_name", "listing_date",
    "removal_date", "readmission_date", "normal_market_status",
    "normal_market_eligibility", "deletion_flag", "security_type",
    "source", "source_url", "retrieved_at",
]


def _write_status(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=STATUS_FIELDS)
        writer.writeheader()
        for row in rows:
            base = {
                "observation_date": "",
                "exchange": "NSE",
                "segment": "CM",
                "symbol": "ABC",
                "series": "EQ",
                "isin": "INE000A01000",
                "exchange_instrument_id": "1001",
                "instrument_name": "ABC LTD",
                "listing_date": "",
                "removal_date": "",
                "readmission_date": "",
                "normal_market_status": "6",
                "normal_market_eligibility": "1",
                "deletion_flag": "N",
                "security_type": "",
                "source": "NSE CM MII Security File",
                "source_url": "https://www.nseindia.com/all-reports",
                "retrieved_at": "2026-12-13T00:00:00+00:00",
            }
            base.update(row)
            writer.writerow(base)
    return path


def _market_row(
    day: date,
    symbol: str = "ABC",
    series: str = "EQ",
    isin: str = "INE000A01000",
    instrument_id: str = "1001",
    close: float = 100.0,
    volume: int = 1000,
    turnover: float = 100000.0,
    trades: int = 10,
    row_number: int = 2,
) -> dict:
    return {
        "date": day,
        "symbol": symbol,
        "series": series,
        "isin": isin,
        "exchange_instrument_id": instrument_id,
        "session_id": "F1",
        "source_row_number": row_number,
        "open": close,
        "close": close,
        "volume": volume,
        "turnover": turnover,
        "trades": trades,
    }


def _write_market(root: Path, day: date, rows: list[dict]) -> Path:
    path = (
        root / "provider=nse_cm_all_series" / "interval=1d"
        / f"year={day.year}" / f"date={day.isoformat()}.parquet"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        rows,
        schema_overrides={
            "date": pl.Date,
            "exchange_instrument_id": pl.String,
            "session_id": pl.String,
            "source_row_number": pl.Int64,
            "volume": pl.Int64,
            "trades": pl.Int64,
        },
    ).write_parquet(path)
    return path


def _build(
    tmp_path: Path,
    status_rows: list[dict],
    market_days: list[tuple[date, list[dict]]],
    start: date,
    end: date,
    output_name: str = "universe",
    policy: UniversePolicy | None = None,
):
    status = _write_status(tmp_path / "statuses.csv", status_rows)
    raw = tmp_path / "raw"
    for day, rows in market_days:
        _write_market(raw, day, rows)
    result = build_point_in_time_universe(
        status,
        raw,
        start,
        end,
        tmp_path / output_name,
        policy or UniversePolicy(),
    )
    return result


def test_exact_date_mii_evidence_creates_eligible_member_for_next_session(tmp_path):
    result = _build(
        tmp_path,
        [{"observation_date": "2026-01-01"}],
        [
            (date(2026, 1, 1), [_market_row(date(2026, 1, 1))]),
            (date(2026, 1, 2), [_market_row(date(2026, 1, 2), close=101)]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
    )

    row = result.rows[0].row(0, named=True)
    assert row["decision_date"] == date(2026, 1, 1)
    assert row["trade_date"] == date(2026, 1, 2)
    assert row["membership_status"] == "eligible"
    assert row["market_close"] == 100.0
    assert row["market_data_available"] is True


def test_sparse_market_evidence_preserves_nullable_numeric_columns(tmp_path):
    day = date(2026, 1, 1)
    result = _build(
        tmp_path,
        [{"observation_date": str(day)}],
        [
            (day, [_market_row(day, symbol="DEF", isin="INE000B01000", instrument_id="2001")]),
            (date(2026, 1, 2), [_market_row(date(2026, 1, 2))]),
        ],
        day,
        day,
    )
    frame = result.rows[0]
    assert frame["market_volume"].dtype == pl.Int64
    assert frame["market_turnover"].dtype == pl.Float64
    assert frame["market_volume"].item() is None


def test_missing_exact_mii_snapshot_is_unknown_not_eligible(tmp_path):
    result = _build(
        tmp_path,
        [],
        [
            (date(2026, 1, 1), [_market_row(date(2026, 1, 1))]),
            (date(2026, 1, 2), [_market_row(date(2026, 1, 2))]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
    )

    row = result.rows[0].row(0, named=True)
    assert row["membership_status"] == "unknown"
    assert row["eligibility_reason"] == "no_exact_mii_snapshot"
    assert row["status_evidence_complete"] is False
    assert result.summary["missing_status_decision_dates"] == 1


def test_future_mii_snapshot_cannot_make_past_date_eligible(tmp_path):
    result = _build(
        tmp_path,
        [{"observation_date": "2026-01-02"}],
        [
            (date(2026, 1, 1), [_market_row(date(2026, 1, 1))]),
            (date(2026, 1, 2), [_market_row(date(2026, 1, 2))]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
    )

    assert result.rows[0]["membership_status"].item() == "unknown"
    assert result.rows[0]["status_observation_date"].item() is None


def test_missing_bhavcopy_does_not_remove_eligible_security(tmp_path):
    result = _build(
        tmp_path,
        [{"observation_date": "2026-01-01"}],
        [
            (date(2026, 1, 1), [
                _market_row(
                    date(2026, 1, 1), symbol="OTHER",
                    isin="INE000B01000", instrument_id="2002",
                )
            ]),
            (date(2026, 1, 2), [
                _market_row(
                    date(2026, 1, 2), symbol="OTHER",
                    isin="INE000B01000", instrument_id="2002",
                )
            ]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
    )

    row = result.rows[0].row(0, named=True)
    assert row["membership_status"] == "eligible"
    assert row["market_data_available"] is False
    assert row["tradability_status"] == "eligible_without_filters"


def test_symbol_transition_does_not_duplicate_security(tmp_path):
    result = _build(
        tmp_path,
        [
            {
                "observation_date": "2026-01-01",
                "symbol": "OLD",
                "exchange_instrument_id": "1000",
                "normal_market_status": "3",
                "normal_market_eligibility": "0",
                "deletion_flag": "Y",
            },
            {
                "observation_date": "2026-01-01",
                "symbol": "NEW",
                "exchange_instrument_id": "1001",
            },
        ],
        [
            (date(2026, 1, 1), [_market_row(
                date(2026, 1, 1), symbol="NEW", instrument_id="1001"
            )]),
            (date(2026, 1, 2), [_market_row(
                date(2026, 1, 2), symbol="NEW", instrument_id="1001"
            )]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
    )

    frame = result.rows[0]
    assert frame.height == 1
    assert frame["membership_status"].item() == "eligible"
    assert frame["symbol_at_decision"].item() == "NEW"
    assert frame["observed_symbols"].item() == "NEW|OLD"


def test_different_series_remain_distinct(tmp_path):
    result = _build(
        tmp_path,
        [
            {"observation_date": "2026-01-01", "series": "EQ"},
            {
                "observation_date": "2026-01-01",
                "series": "SM",
                "exchange_instrument_id": "2002",
            },
        ],
        [
            (date(2026, 1, 1), [
                _market_row(date(2026, 1, 1), series="EQ"),
                _market_row(
                    date(2026, 1, 1), series="SM", instrument_id="2002", row_number=3
                ),
            ]),
            (date(2026, 1, 2), [
                _market_row(date(2026, 1, 2), series="EQ"),
                _market_row(
                    date(2026, 1, 2), series="SM", instrument_id="2002", row_number=3
                ),
            ]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
        policy=UniversePolicy(series=("EQ", "SM")),
    )

    assert result.rows[0].height == 2
    assert set(result.rows[0]["series"].to_list()) == {"EQ", "SM"}
    assert result.rows[0]["canonical_identity"].n_unique() == 2


def test_multiple_eligible_identities_for_one_isin_series_are_conflict(tmp_path):
    result = _build(
        tmp_path,
        [
            {"observation_date": "2026-01-01", "symbol": "ABC", "exchange_instrument_id": "1001"},
            {"observation_date": "2026-01-01", "symbol": "ABC-ALT", "exchange_instrument_id": "1002"},
        ],
        [
            (date(2026, 1, 1), [_market_row(date(2026, 1, 1))]),
            (date(2026, 1, 2), [_market_row(date(2026, 1, 2))]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
    )

    row = result.rows[0].row(0, named=True)
    assert row["membership_status"] == "conflict"
    assert row["eligibility_reason"] == "multiple_eligible_exchange_identities"
    assert row["symbol_at_decision"] == ""


def test_liquidity_lookback_excludes_future_bar(tmp_path):
    policy = UniversePolicy(
        liquidity_lookback_sessions=2,
        min_price=15.0,
    )
    result = _build(
        tmp_path,
        [{"observation_date": "2026-01-01"}],
        [
            (date(2025, 12, 31), [_market_row(
                date(2025, 12, 31), close=10.0
            )]),
            (date(2026, 1, 1), [_market_row(
                date(2026, 1, 1), close=10.0
            )]),
            (date(2026, 1, 2), [_market_row(
                date(2026, 1, 2), close=100.0
            )]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
        policy=policy,
    )

    row = result.rows[0].row(0, named=True)
    assert row["market_close"] == 10.0
    assert row["tradability_status"] == "not_tradable"
    assert row["tradability_reason"] == "min_price"
    assert row["liquidity_observed_dates"] == 2


def test_liquidity_average_aggregates_multiple_sessions_per_date(tmp_path):
    policy = UniversePolicy(
        liquidity_lookback_sessions=1,
        min_average_volume=1500,
    )
    two_sessions = [
        _market_row(
            date(2026, 1, 1), close=100, volume=1000,
            turnover=100000, row_number=2,
        ),
        _market_row(
            date(2026, 1, 1), close=101, volume=1000,
            turnover=101000, row_number=3,
        ),
    ]
    result = _build(
        tmp_path,
        [{"observation_date": "2026-01-01"}],
        [
            (date(2026, 1, 1), two_sessions),
            (date(2026, 1, 2), [_market_row(date(2026, 1, 2), close=102)]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
        policy=policy,
    )

    row = result.rows[0].row(0, named=True)
    assert row["average_volume"] == 2000.0
    assert row["average_turnover"] == 201000.0
    assert row["liquidity_market_rows"] == 2
    assert row["liquidity_observed_dates"] == 1
    assert row["tradability_status"] == "tradable"


def test_after_close_timing_does_not_use_next_session_prices(tmp_path):
    result = _build(
        tmp_path,
        [{"observation_date": "2026-01-01"}],
        [
            (date(2026, 1, 1), [_market_row(
                date(2026, 1, 1), close=20.0, turnover=20000
            )]),
            (date(2026, 1, 2), [_market_row(
                date(2026, 1, 2), close=200.0, turnover=200000
            )]),
        ],
        date(2026, 1, 1),
        date(2026, 1, 1),
    )

    row = result.rows[0].row(0, named=True)
    assert row["decision_date"] == date(2026, 1, 1)
    assert row["trade_date"] == date(2026, 1, 2)
    assert row["market_observation_date"] == date(2026, 1, 1)
    assert row["market_close"] == 20.0
    assert row["market_turnover"] == 20000.0


def test_repeated_build_is_deterministic_with_explicit_overwrite(tmp_path):
    status = _write_status(
        tmp_path / "statuses.csv",
        [{"observation_date": "2026-01-01"}],
    )
    raw = tmp_path / "raw"
    _write_market(raw, date(2026, 1, 1), [_market_row(date(2026, 1, 1))])
    _write_market(raw, date(2026, 1, 2), [_market_row(date(2026, 1, 2))])
    output = tmp_path / "universe"

    first = build_point_in_time_universe(
        status, raw, date(2026, 1, 1), date(2026, 1, 1),
        output, UniversePolicy(),
    )
    write_universe_summary(first, output / "summary.json")
    first_path = first.output_paths[0]
    first_hash = hashlib.sha256(first_path.read_bytes()).hexdigest()

    second = build_point_in_time_universe(
        status, raw, date(2026, 1, 1), date(2026, 1, 1),
        output, UniversePolicy(), overwrite=True,
    )
    write_universe_summary(second, output / "summary.json")
    second_hash = hashlib.sha256(second.output_paths[0].read_bytes()).hexdigest()

    assert first_hash == second_hash
    assert first.summary["membership_status_counts"] == second.summary["membership_status_counts"]
    assert json.loads((output / "summary.json").read_text())["rows"] == 1


def test_existing_output_requires_explicit_overwrite(tmp_path):
    status = _write_status(
        tmp_path / "statuses.csv",
        [{"observation_date": "2026-01-01"}],
    )
    raw = tmp_path / "raw"
    _write_market(raw, date(2026, 1, 1), [_market_row(date(2026, 1, 1))])
    _write_market(raw, date(2026, 1, 2), [_market_row(date(2026, 1, 2))])

    build_point_in_time_universe(
        status, raw, date(2026, 1, 1), date(2026, 1, 1),
        tmp_path / "universe", UniversePolicy(),
    )
    with pytest.raises(FileExistsError, match="overwrite"):
        build_point_in_time_universe(
            status, raw, date(2026, 1, 1), date(2026, 1, 1),
            tmp_path / "universe", UniversePolicy(),
        )
