from datetime import date

from indian_equity_ai.reference.corporate_action_resolution import (
    build_corporate_action_resolution_summary,
    resolve_corporate_action_identities,
    write_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_actions import CorporateAction
from indian_equity_ai.reference.security_identity import (
    IdentityObservation,
    SymbolTransition,
)


def _action(
    symbol: str = "AAA",
    series: str | None = "EQ",
    isin: str | None = None,
    ex_date: date = date(2025, 1, 10),
) -> CorporateAction:
    return CorporateAction(
        symbol=symbol,
        series=series,
        isin=isin,
        action_type="dividend",
        ex_date=ex_date,
        source="NSE corporate actions",
    )


def _identity(
    symbol: str = "AAA",
    series: str = "EQ",
    isin: str | None = "INE000A01001",
    source: str = "NSE CM MII Security File",
    day: date = date(2025, 1, 10),
) -> IdentityObservation:
    return IdentityObservation(
        observation_date=day,
        exchange="NSE",
        segment="CM",
        symbol=symbol,
        series=series,
        isin=isin,
        exchange_instrument_id="1001",
        source=source,
        source_url="https://www.nseindia.com/all-reports",
    )


def test_resolves_from_identity_observation_without_ohlcv_bar():
    result = resolve_corporate_action_identities(
        [_action()], [_identity()]
    )[0]

    assert result.resolution_status == "resolved_from_exact_identity_observation"
    assert result.isin == "INE000A01001"
    assert result.evidence_sources == ("NSE CM MII Security File",)


def test_resolves_non_eq_series_when_exact_identity_evidence_exists():
    result = resolve_corporate_action_identities(
        [_action(series="BE")], [_identity(series="BE")]
    )[0]

    assert result.resolution_status == "resolved_from_exact_identity_observation"


def test_does_not_resolve_without_series_even_when_isin_is_present():
    result = resolve_corporate_action_identities(
        [_action(series=None, isin="INE000A01001")], [_identity()]
    )[0]

    assert result.resolution_status == "unresolved_missing_series"
    assert not result.evidence_sources


def test_does_not_use_nearest_date_identity_observation():
    result = resolve_corporate_action_identities(
        [_action()], [_identity(day=date(2025, 1, 9))]
    )[0]

    assert result.resolution_status == "unresolved_no_exact_date_identity_evidence"


def test_explicit_symbol_transition_is_used_with_exact_date_identity():
    transition = SymbolTransition(
        effective_date=date(2025, 1, 10),
        exchange="NSE",
        segment="CM",
        old_symbol="AAA",
        new_symbol="BBB",
        source="NSE symbol change history",
    )
    result = resolve_corporate_action_identities(
        [_action(symbol="AAA")],
        [_identity(symbol="BBB")],
        [transition],
    )[0]

    assert result.resolution_status == "resolved_from_explicit_transition"
    assert result.resolved_symbol == "BBB"
    assert result.isin == "INE000A01001"


def test_market_observation_source_is_reported_separately():
    result = resolve_corporate_action_identities(
        [_action()], [_identity(source="tejhq")]
    )[0]

    assert result.resolution_status == "resolved_from_exact_market_observation"


def test_isin_mismatch_is_not_silently_accepted():
    result = resolve_corporate_action_identities(
        [_action(isin="INE999Z01099")], [_identity()]
    )[0]

    assert result.resolution_status == "unresolved_isin_mismatch"


def test_summary_and_csv_preserve_status_and_evidence(tmp_path):
    resolutions = resolve_corporate_action_identities(
        [_action(), _action(series=None)], [_identity()]
    )
    summary = build_corporate_action_resolution_summary(resolutions)
    output = tmp_path / "nested" / "resolutions.csv"
    write_corporate_action_resolution_csv(resolutions, output)

    assert summary["total_actions"] == 2
    assert summary["resolved_actions"] == 1
    assert summary["unresolved_actions"] == 1
    assert summary["policy"]["nearest_date_fallback"] is False
    rows = output.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 3
    assert "resolved_from_exact_identity_observation" in rows[1]
    assert "NSE CM MII Security File" in rows[1]
