import gzip
import json
from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from indian_equity_ai.ingestion.nse_security_master import (
    build_market_identity_observations,
    read_nse_security_master_csv,
    read_nse_symbol_transitions_csv,
)
from indian_equity_ai.reference.security_identity import (
    IdentityObservation,
    IdentityResolutionError,
    SymbolTransition,
    read_identity_observations_csv,
    read_security_status_observations_csv,
    read_symbol_transitions_csv,
    resolve_identity,
    resolve_symbol_at_date,
    write_identity_observations_csv,
    write_security_status_observations_csv,
    write_symbol_transitions_csv,
)


def _observation(day: date, symbol: str, isin: str | None) -> IdentityObservation:
    return IdentityObservation(
        observation_date=day,
        exchange="NSE",
        segment="CM",
        symbol=symbol,
        series="EQ",
        isin=isin,
        exchange_instrument_id="2885",
        source="test",
    )


def test_security_master_import_separates_identity_and_status(tmp_path):
    source = tmp_path / "security.csv.gz"
    header = (
        "FinInstrmId,TckrSymb,SctySrs,FinInstrmNm,ISIN,NewBrdLotQty,"
        "SctyTp,ListgDt,RmvlDt,RadmssnDt,SctyStsNrmlMkt,"
        "ElgbltyNrmlMkt,DelFlg\n"
    )
    row = (
        "2885,RELIANCE,EQ,RELIANCE INDUSTRIES LIMITED,INE002A01018,1,"
        "0,864604800,0,0,2,1,N\n"
        "4615,RELIANCE,BE,RELIANCE INDUSTRIES LIMITED,INE002A01018,1,"
        "0,864604800,0,0,2,1,N\n"
    )
    with gzip.open(source, "wt", encoding="utf-8") as handle:
        handle.write(header + row)

    result = read_nse_security_master_csv(
        source, date(2026, 12, 11),
        retrieved_at=datetime(2026, 12, 13, tzinfo=UTC),
    )

    assert len(result.identity_observations) == 2
    assert len(result.status_observations) == 2
    assert {item.series for item in result.identity_observations} == {"EQ", "BE"}
    assert result.identity_observations[0].isin == "INE002A01018"
    assert result.identity_observations[0].exchange_instrument_id == "2885"
    assert result.status_observations[0].listing_date == date(1997, 5, 26)
    assert result.status_observations[0].deletion_flag == "N"
    assert result.skipped_rows == 0
    status_path = tmp_path / "statuses.csv"
    write_security_status_observations_csv(
        result.status_observations, status_path
    )
    assert read_security_status_observations_csv(
        status_path
    ) == result.status_observations


def test_symbol_transition_resolves_old_or_new_symbol_at_date():
    transitions = [
        SymbolTransition(
            date(2025, 1, 20), "NSE", "CM", "OLD", "MID", "NSE"
        ),
        SymbolTransition(
            date(2025, 6, 10), "NSE", "CM", "MID", "NEW", "NSE"
        ),
    ]

    assert resolve_symbol_at_date("NEW", date(2025, 1, 1), transitions) == "OLD"
    assert resolve_symbol_at_date("OLD", date(2025, 3, 1), transitions) == "MID"
    assert resolve_symbol_at_date("OLD", date(2025, 7, 1), transitions) == "NEW"
    assert resolve_symbol_at_date("MID", date(2025, 3, 1), transitions) == "MID"


def test_identity_resolution_uses_exact_date_and_rejects_conflicts():
    day = date(2025, 1, 20)
    observations = [
        _observation(day - timedelta(days=1), "OLD", "INE000A01001"),
        _observation(day, "NEW", "INE000A01002"),
    ]
    transition = SymbolTransition(
        day, "NSE", "CM", "OLD", "NEW", "NSE symbol change"
    )

    resolved = resolve_identity("OLD", "EQ", day, observations, [transition])
    assert resolved.resolved_symbol == "NEW"
    assert resolved.isin == "INE000A01002"
    assert len(resolved.observations) == 1
    assert resolved.security_identity is not None
    assert resolved.security_identity.isin == "INE000A01002"

    no_exact = resolve_identity(
        "OLD", "EQ", day.replace(day=19), observations, [transition]
    )
    assert no_exact.isin == "INE000A01001"
    with pytest.raises(IdentityResolutionError, match="Conflicting"):
        resolve_identity(
            "NEW", "EQ", day,
            observations + [_observation(day, "NEW", "INE999Z01099")],
        )


def test_market_identity_observation_builder_skips_legacy_rows(tmp_path):
    provider_dir = tmp_path / "provider=tejhq" / "interval=1d"
    provider_dir.mkdir(parents=True)
    pl.DataFrame({
        "date": [date(2025, 1, 1)],
        "symbol": ["AAA"],
        "open": [1.0],
        "high": [2.0],
        "low": [0.5],
        "close": [1.5],
        "volume": [10],
    }).write_parquet(provider_dir / "symbol=AAA.parquet")
    pl.DataFrame({
        "date": [date(2025, 1, 2)],
        "symbol": ["BBB"],
        "series": ["EQ"],
        "isin": ["INE000B01001"],
        "exchange_instrument_id": [None],
        "open": [1.0],
        "high": [2.0],
        "low": [0.5],
        "close": [1.5],
        "volume": [10],
    }).write_parquet(provider_dir / "symbol=BBB.parquet")
    (provider_dir / "symbol=BBB.manifest.json").write_text(
        json.dumps({"retrieved_at_utc": "2025-01-03T00:00:00+00:00"})
    )

    observations, skipped = build_market_identity_observations(tmp_path, "tejhq")

    assert skipped == 1
    assert len(observations) == 1
    assert observations[0].symbol == "BBB"
    assert observations[0].isin == "INE000B01001"


def test_nse_symbol_changes_and_canonical_round_trip(tmp_path):
    source = tmp_path / "symbolchange.csv"
    source.write_text(
        "NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
        "Company,OLD,NEW,20-JAN-2025\n",
        encoding="utf-8",
    )
    result = read_nse_symbol_transitions_csv(
        source, retrieved_at=datetime(2025, 1, 21, tzinfo=UTC)
    )
    output = tmp_path / "transitions.csv"
    write_symbol_transitions_csv(result.transitions, output)
    assert read_symbol_transitions_csv(output) == result.transitions

    observations = [_observation(date(2025, 1, 20), "NEW", "INE000N01001")]
    identity_output = tmp_path / "observations.csv"
    write_identity_observations_csv(observations, identity_output)
    assert read_identity_observations_csv(identity_output) == observations
