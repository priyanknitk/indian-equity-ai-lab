from datetime import date

from indian_equity_ai.reference.corporate_action_gap_audit import (
    build_corporate_action_identity_gap_audit,
    read_corporate_action_resolution_csv,
    write_corporate_action_identity_gap_audit,
    write_corporate_action_identity_gap_summary,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    resolve_corporate_action_identities,
    write_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_actions import CorporateAction
from indian_equity_ai.reference.security_identity import IdentityObservation


def _action(
    symbol: str = "AAA",
    series: str = "EQ",
    ex_date: date = date(2025, 1, 10),
) -> CorporateAction:
    return CorporateAction(
        symbol=symbol,
        series=series,
        isin=None,
        action_type="dividend",
        ex_date=ex_date,
        source="NSE corporate actions",
    )


def _observation(day: date, source: str) -> IdentityObservation:
    return IdentityObservation(
        observation_date=day,
        exchange="NSE",
        segment="CM",
        symbol="AAA",
        series="EQ",
        isin="INE000A01001",
        exchange_instrument_id="1001",
        source=source,
        source_url="https://example.test/source",
    )


def test_gap_audit_reports_bracketing_market_observations_without_resolving():
    resolutions = resolve_corporate_action_identities(
        [_action()],
        [
            _observation(date(2025, 1, 9), "tejhq"),
            _observation(date(2025, 1, 13), "tejhq"),
        ],
    )

    rows, summary = build_corporate_action_identity_gap_audit(
        resolutions, [], [
            _observation(date(2025, 1, 9), "tejhq"),
            _observation(date(2025, 1, 13), "tejhq"),
        ],
    )

    assert resolutions[0].resolution_status == "unresolved_no_exact_date_identity_evidence"
    assert rows[0]["diagnostic_category"] == "market_observations_on_both_sides"
    assert rows[0]["market_previous_observation_date"] == "2025-01-09"
    assert rows[0]["market_previous_calendar_days"] == 1
    assert rows[0]["market_next_observation_date"] == "2025-01-13"
    assert rows[0]["market_next_calendar_days"] == 3
    assert summary["unresolved_actions"] == 1
    assert summary["policy"]["neighboring_observations_are_resolution_evidence"] is False


def test_gap_audit_groups_by_series_action_type_year_and_symbol():
    actions = [
        _action(ex_date=date(2025, 1, 10)),
        _action(ex_date=date(2025, 2, 10)),
        _action(symbol="BBB", series="SM", ex_date=date(2026, 2, 10)),
    ]
    resolutions = resolve_corporate_action_identities(actions, [])
    rows, summary = build_corporate_action_identity_gap_audit(
        resolutions, [], []
    )

    assert len(rows) == 3
    assert summary["distinct_unresolved_symbols"] == 2
    assert summary["year_status_counts"]["2025"][
        "unresolved_no_exact_date_identity_evidence"
    ] == 2
    assert summary["series_status_counts"]["SM"][
        "unresolved_series_outside_eq_market_history"
    ] == 1
    assert summary["action_type_status_counts"]["dividend"][
        "unresolved_no_exact_date_identity_evidence"
    ] == 2


def test_gap_audit_csv_reader_and_writers_round_trip(tmp_path):
    resolutions = resolve_corporate_action_identities([_action()], [])
    resolution_path = tmp_path / "resolutions.csv"
    write_corporate_action_resolution_csv(resolutions, resolution_path)
    loaded = read_corporate_action_resolution_csv(resolution_path)
    rows, summary = build_corporate_action_identity_gap_audit(loaded, [], [])

    csv_path = tmp_path / "audit" / "gap_details.csv"
    json_path = tmp_path / "audit" / "summary.json"
    write_corporate_action_identity_gap_audit(rows, csv_path)
    write_corporate_action_identity_gap_summary(summary, json_path)

    assert len(read_corporate_action_resolution_csv(resolution_path)) == 1
    assert "diagnostic_category" in csv_path.read_text(encoding="utf-8")
    assert '"resolution_modified": false' in json_path.read_text(encoding="utf-8")
