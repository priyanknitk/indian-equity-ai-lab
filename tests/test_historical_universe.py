import pytest

from indian_equity_ai.research.historical_universe import (
    BASE,
    BOTH,
    LIQUID,
    WEIGHTED,
    period_returns,
    weights,
)

A = ("INE000000001", "1", "EQ")
B = ("INE000000002", "2", "EQ")
C = ("INE000000003", "3", "EQ")


def test_liquidity_filter_and_weights_are_independent_and_retain_cash_budget():
    allocations = weights({A: 250_000_000, B: 1_000_000_000, C: 4_000_000_000})
    assert allocations[BASE] == pytest.approx({A: 1 / 3, B: 1 / 3, C: 1 / 3})
    assert allocations[WEIGHTED] == pytest.approx({A: 1 / 7, B: 2 / 7, C: 4 / 7})
    assert allocations[LIQUID] == {B: 0.5, C: 0.5}
    assert allocations[BOTH] == pytest.approx({B: 1 / 3, C: 2 / 3})
    sleeves = {
        A: {"return": -1, "unresolved": True},
        B: {"return": 0, "unresolved": False},
        C: {"return": 0.15, "unresolved": False},
    }
    period = period_returns(allocations, sleeves)
    assert period[BOTH]["return"] == pytest.approx(0.10)
    assert period[BASE]["unresolved_budget"] == pytest.approx(1 / 3)
    assert period[WEIGHTED]["effective_names"] == pytest.approx(49 / 21)
