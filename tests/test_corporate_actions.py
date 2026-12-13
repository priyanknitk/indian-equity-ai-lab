from datetime import date
from decimal import Decimal

import pytest

from indian_equity_ai.reference.corporate_actions import (
    CorporateAction,
    build_price_adjustment_factors,
    read_corporate_actions_csv,
)


def action(action_type: str, ex_date: date, ratio: str | None = None) -> CorporateAction:
    return CorporateAction(
        symbol="RELIANCE",
        action_type=action_type,
        ex_date=ex_date,
        source="NSE export",
        shares_per_old_share=Decimal(ratio) if ratio else None,
    )


def test_bonus_adjustment_applies_only_before_ex_date():
    event = action("bonus", date(2024, 9, 26), "2")
    factors = build_price_adjustment_factors(
        [date(2024, 9, 25), date(2024, 9, 26), date(2024, 9, 27)], [event]
    )
    assert factors[date(2024, 9, 25)] == Decimal("0.5")
    assert factors[date(2024, 9, 26)] == Decimal(1)
    assert factors[date(2024, 9, 27)] == Decimal(1)


def test_multiple_share_count_events_compound():
    events = [
        action("bonus", date(2024, 6, 1), "2"),
        action("split", date(2024, 9, 1), "5"),
    ]
    factors = build_price_adjustment_factors(
        [date(2024, 1, 1), date(2024, 7, 1), date(2024, 9, 2)], events
    )
    assert factors[date(2024, 1, 1)] == Decimal("0.1")
    assert factors[date(2024, 7, 1)] == Decimal("0.2")


def test_dividend_is_not_silently_price_adjusted():
    event = CorporateAction(
        symbol="RELIANCE", action_type="dividend", ex_date=date(2024, 9, 1),
        source="NSE export", cash_amount=Decimal(10),
    )
    assert build_price_adjustment_factors([date(2024, 1, 1)], [event])[date(2024, 1, 1)] == 1


def test_split_requires_positive_share_ratio():
    with pytest.raises(ValueError, match="requires a positive"):
        action("split", date(2024, 1, 1))


def test_csv_import_requires_provenance_and_parses_dates(tmp_path):
    path = tmp_path / "actions.csv"
    path.write_text(
        "symbol,series,isin,action_type,ex_date,announcement_date,record_date,"
        "shares_per_old_share,cash_amount,purpose,source,source_url\n"
        "RELIANCE,EQ,INE002A01018,bonus,2024-09-26,2024-08-29,,2,,,NSE,https://nseindia.com\n",
        encoding="utf-8",
    )
    events = read_corporate_actions_csv(path)
    assert len(events) == 1
    assert events[0].isin == "INE002A01018"
    assert events[0].series == "EQ"
    assert events[0].ex_date == date(2024, 9, 26)
    assert events[0].shares_per_old_share == Decimal(2)
    assert events[0].event_id


def test_future_actions_are_not_applied_before_the_as_of_date():
    event = action("bonus", date(2025, 1, 1), "2")
    factors = build_price_adjustment_factors(
        [date(2024, 12, 30), date(2024, 12, 31)], [event]
    )
    assert all(factor == Decimal(1) for factor in factors.values())


def test_adjustment_as_of_date_can_be_explicitly_selected():
    event = action("bonus", date(2024, 9, 26), "2")
    factors = build_price_adjustment_factors(
        [date(2024, 9, 20)], [event], as_of_date=date(2024, 9, 26)
    )
    assert factors[date(2024, 9, 20)] == Decimal("0.5")


def test_interest_is_not_silently_price_adjusted():
    event = CorporateAction(
        symbol="RELIANCE", action_type="interest", ex_date=date(2024, 9, 1),
        source="NSE export", cash_amount=Decimal(5),
    )
    assert build_price_adjustment_factors(
        [date(2024, 1, 1)], [event]
    )[date(2024, 1, 1)] == 1


def test_same_date_split_and_bonus_events_compound_exactly():
    ex_date = date(2024, 9, 26)
    events = [
        action("split", ex_date, "5"),
        action("bonus", ex_date, "2"),
    ]
    factors = build_price_adjustment_factors(
        [date(2024, 9, 25), ex_date, date(2024, 9, 27)], events
    )
    assert factors[date(2024, 9, 25)] == Decimal("0.1")
    assert factors[ex_date] == Decimal(1)
    assert factors[date(2024, 9, 27)] == Decimal(1)


def test_as_of_date_is_inclusive_of_an_action_on_that_date():
    event = action("bonus", date(2024, 9, 26), "2")
    factors = build_price_adjustment_factors(
        [date(2024, 9, 25)], [event], as_of_date=date(2024, 9, 26)
    )
    assert factors[date(2024, 9, 25)] == Decimal("0.5")


def test_as_of_date_before_ex_date_excludes_action():
    event = action("bonus", date(2024, 9, 26), "2")
    factors = build_price_adjustment_factors(
        [date(2024, 9, 20)], [event], as_of_date=date(2024, 9, 25)
    )
    assert factors[date(2024, 9, 20)] == Decimal(1)


def test_factor_results_are_independent_of_event_and_date_order():
    events = [
        action("bonus", date(2024, 6, 1), "2"),
        action("split", date(2024, 9, 1), "5"),
    ]
    dates = [date(2024, 9, 2), date(2024, 1, 1), date(2024, 7, 1)]
    expected = {
        date(2024, 1, 1): Decimal("0.1"),
        date(2024, 7, 1): Decimal("0.2"),
        date(2024, 9, 2): Decimal(1),
    }
    assert build_price_adjustment_factors(dates, events) == expected
    assert build_price_adjustment_factors(dates, list(reversed(events))) == expected


def test_duplicate_trading_dates_produce_one_factor_entry():
    trading_date = date(2024, 1, 1)
    factors = build_price_adjustment_factors([trading_date, trading_date], [])
    assert factors == {trading_date: Decimal(1)}


def test_empty_trading_dates_return_no_factors():
    assert build_price_adjustment_factors([], [action("bonus", date(2024, 1, 1), "2")]) == {}


@pytest.mark.parametrize("action_type", ["dividend", "interest", "rights", "buyback", "other"])
def test_non_share_count_actions_never_change_price_factors(action_type):
    event = CorporateAction(
        symbol="RELIANCE",
        action_type=action_type,
        ex_date=date(2024, 9, 1),
        source="NSE export",
        cash_amount=Decimal("10"),
    )
    factors = build_price_adjustment_factors([date(2024, 1, 1)], [event])
    assert factors[date(2024, 1, 1)] == Decimal(1)
