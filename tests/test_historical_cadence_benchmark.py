import pytest

from indian_equity_ai.research.experiment_002 import BENCHMARK, LONG_BOOK, SHORT_BOOK
from indian_equity_ai.research.historical_cadence_benchmark import BROAD_NAME, compare


def test_benchmark_attribution_matches_cost_scenario_and_preserves_portfolio_returns():
    def books(long, short, large):
        return {"compounded_net_returns": {LONG_BOOK: long, SHORT_BOOK: short, BENCHMARK: large}}

    frozen = {
        "scenarios": {
            "25 bps, zero recovery": books(-0.20, -0.30, 0.09),
            "25 bps, last-open recovery": books(-0.12, -0.22, 0.09),
            "0 bps, zero recovery": books(-0.07, -0.09, 0.10),
        }
    }
    result = compare(frozen, {25: 0.04, 0: 0.05})
    gross = result["scenarios"]["0 bps, zero recovery"]
    assert gross["broad_minus_large_cap"] + gross["20_session_minus_broad"] == pytest.approx(-0.17)
    assert result["scenarios"]["25 bps, last-open recovery"][BROAD_NAME] == 0.04
    assert result["mark_sensitivity"][LONG_BOOK] == pytest.approx(0.08)
    assert BROAD_NAME not in frozen["scenarios"]["0 bps, zero recovery"]["compounded_net_returns"]
