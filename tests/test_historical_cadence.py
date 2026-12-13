from datetime import date
from decimal import Decimal

import polars as pl
import pytest

from indian_equity_ai.reference.corporate_actions import CorporateAction
from indian_equity_ai.research.experiment_002 import LONG_BOOK, SHORT_BOOK, Holding
from indian_equity_ai.research.historical_cadence import account_for_exceptions
from indian_equity_ai.research.historical_cadence_inputs import normalize_predecessor_isins
from indian_equity_ai.research.momentum_volume import Bar, compounded, trade


def test_capital_event_at_rebalance_blocks_new_buy_and_marks_old_position():
    decision, first, boundary, terminal = [date(2024, 3, day) for day in (4, 5, 6, 7)]
    identity = ("INE000000001", "1", "EQ")
    bars = {
        day: {identity: Bar(price, price, 100, 100_000_000, 1.0)}
        for day, price in ((first, 100), (boundary, 50), (terminal, 55))
    }
    plans = [
        Holding(LONG_BOOK, decision, [first, boundary], {identity: "A"}),
        Holding(SHORT_BOOK, first, [boundary, terminal], {identity: "A"}),
    ]
    blocked, recoveries, evidence = account_for_exceptions(
        plans, bars, {}, {}, {(boundary, "A")}, set()
    )
    assert recoveries == {(boundary, identity): 100}
    assert blocked == {(boundary, identity)}
    assert len(evidence) == 2
    held = trade(plans[0].opens, bars, [identity], 1, 25, mark_recoveries=recoveries)
    assert compounded(held.returns) == pytest.approx(1 / 1.0025 - 1)
    assert held.fees == pytest.approx(0.0025 / 1.0025)
    assert not held.exit_dates
    unfilled = trade(plans[1].opens, bars, [identity], 1, 25, blocked_entries=blocked)
    assert unfilled.fills == [False]
    assert unfilled.returns == [0]


def test_filing_isin_relaxed_only_for_exact_predecessor_and_same_instrument(tmp_path):
    prior, event = date(2024, 7, 9), date(2024, 7, 10)
    folder = tmp_path / "year=2024"
    folder.mkdir()
    for day, isins, ids in (
        (prior, ["INE000000001", "INE000000002"], ["1", "2"]),
        (event, ["INE000000003", "INE000000004"], ["1", "3"]),
    ):
        pl.DataFrame(
            {
                "symbol": ["A", "B"],
                "series": ["EQ", "EQ"],
                "isin": isins,
                "exchange_instrument_id": ids,
            }
        ).write_parquet(folder / f"date={day}.parquet")
    actions = [
        CorporateAction(
            symbol=s,
            series="EQ",
            isin=i,
            action_type="split",
            ex_date=event,
            shares_per_old_share=Decimal(2),
            source="NSE",
        )
        for s, i in (("A", "INE000000001"), ("B", "INE000000002"))
    ]
    first, second = normalize_predecessor_isins(actions, tmp_path)
    assert first.isin is None
    assert second == actions[1]
