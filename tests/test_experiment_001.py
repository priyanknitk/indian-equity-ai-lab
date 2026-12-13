import tomllib
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from indian_equity_ai.research import experiment_001
from indian_equity_ai.research.diagnose_exp_001 import diagnose
from indian_equity_ai.research.momentum_volume import (
    PROXY,
    Bar,
    ExperimentError,
    Period,
    Protocol,
    Signal,
    compounded,
    confidence,
    rank,
    trade,
    walk_forward,
)
from indian_equity_ai.research.successor_exits import load_successor_exits

A = ("INE000000001", "1", "EQ")
B = ("INE000000002", "2", "EQ")
C = ("INE000000003", "3", "EQ")
DATES = [date(2026, 1, 1) + timedelta(days=i) for i in range(9)]
CONFIG = Path(__file__).resolve().parents[1] / "config" / "experiment_001.toml"


@pytest.fixture
def protocol():
    return replace(
        Protocol(**tomllib.loads(CONFIG.read_text())),
        panel_start=DATES[0],
        panel_end=DATES[-1],
        evaluation_start=DATES[2],
        momentum_sessions=2,
        volume_sessions=2,
        min_average_turnover_inr=1,
        volume_weight=0.75,
        holding_sessions=2,
        positions=1,
        fold_periods=1,
        bootstrap_samples=100,
        bootstrap_block_periods=2,
        bootstrap_min_periods=3,
    )


def bar(price, volume=100, factor=1.0):
    return Bar(price, price, volume, 1_000, factor)


def test_rank_uses_causal_features_and_exact_identity(protocol):
    renamed = (B[0], "other-instrument", "EQ")
    history = [
        {A: bar(50, factor=0.5), B: bar(50, factor=0.5), renamed: bar(51)},
        {A: bar(50, factor=0.5), B: bar(50, factor=0.5)},
        {A: bar(60, 200), B: bar(55, 400), C: bar(200, 900)},
    ]
    membership = {A: "A", B: "B", C: "C", renamed: "BNEW"}
    ranked = rank(history, membership, protocol)
    assert ranked == rank(history, membership, protocol, rebase=True)
    assert [signal.identity for signal in ranked["momentum_only"]] == [A, B]
    assert [signal.identity for signal in ranked["momentum_volume"]] == [B, A]
    assert ranked["momentum_volume"][0].relative_volume == 2
    future_split_scaled = [
        {key: bar(row.close / 4, row.volume, row.factor / 4) for key, row in day.items()}
        for day in history
    ]
    assert ranked == rank(future_split_scaled, membership, protocol, rebase=True)


def test_walk_forward_never_reselects_using_next_open_or_future_membership(protocol):
    bars = {day: {A: bar(100 + i), B: bar(100)} for i, day in enumerate(DATES)}
    members = {day: {A: "A", B: "B"} for day in DATES}
    first = walk_forward(DATES, bars, members, protocol)[0]
    bars[DATES[3]] = {B: bar(1000)}
    members[DATES[3]] = {B: "B"}
    replay = walk_forward(DATES, bars, members, protocol)[0]
    assert replay == first
    assert replay.dates == DATES[3:6]
    ledger = trade(replay.dates, bars, [A], 1, 25)
    assert ledger.fills == [False]
    assert ledger.returns == [0, 0]


def test_costs_apply_to_both_sides_and_missing_held_bar_is_fatal():
    bars = {day: {A: bar(p)} for day, p in zip(DATES[:3], (100, 105, 110), strict=True)}
    ledger = trade(DATES[:3], bars, [A, B], 2, 50)
    buy = 0.5 / 1.005
    sell = buy * 1.1
    assert compounded(ledger.returns) == pytest.approx(0.5 + sell * 0.995 - 1)
    assert ledger.turnover == pytest.approx(buy + sell)
    assert ledger.fees == pytest.approx(0.005 * (buy + sell))
    assert ledger.fills == [True, False]
    bars[DATES[1]].clear()
    with pytest.raises(ExperimentError, match="Missing held identity open"):
        trade(DATES[:3], bars, [A], 1, 50)


def test_verified_successor_liquidates_to_cash_and_requires_prior_status(tmp_path, protocol):
    entry, sell, end = DATES[3:6]
    bars = {entry: {A: bar(100, factor=0.5)}, sell: {}, end: {}}
    period = Period(
        DATES[2],
        [entry, sell, end],
        {A: "A"},
        {
            "momentum_volume": [Signal(A, 0.15, 3.0, 1.0)],
        },
    )
    status = tmp_path / "status.csv"
    header = (
        "observation_date,isin,series,symbol,exchange_instrument_id,normal_market_status,"
        "normal_market_eligibility,deletion_flag\n"
    )
    old = f"{entry},{A[0]},EQ,A,1,1,0,N\n"
    new = f"{entry},{A[0]},BE,A,2,6,1,N\n"
    status.write_text(header + old + new)
    actions = tmp_path / "actions.csv"
    actions.write_text("action_type,ex_date,source\n")
    raw = tmp_path / "provider=nse_cm_all_series" / "interval=1d" / "year=2026"
    raw.mkdir(parents=True)
    pl.DataFrame(
        {
            "date": [sell],
            "isin": [A[0]],
            "series": ["BE"],
            "symbol": ["A"],
            "exchange_instrument_id": ["2"],
            "open": [220.0],
            "volume": [100],
            "source_row_sha256": ["hash"],
        }
    ).write_parquet(raw / f"date={sell}.parquet")
    successors = load_successor_exits([period], bars, protocol, tmp_path, status, actions)
    ledger = trade(period.dates, bars, [A], 1, 50, successors=successors)
    assert ledger.exit_dates == {A: sell}
    assert ledger.returns == pytest.approx([1.1 * 0.995 / 1.005 - 1, 0])
    status.write_text(header + old + new.replace(str(entry), str(sell)))
    with pytest.raises(ExperimentError, match="No verified EQ-to-BE exit"):
        load_successor_exits([period], bars, protocol, tmp_path, status, actions)


def test_comparison_uses_same_windows_and_is_reproducible(protocol):
    bars = {
        day: {A: bar(100 + i * 3), B: bar(100 + i), PROXY: bar(100 + i * 2)}
        for i, day in enumerate(DATES)
    }
    members = {day: {A: "A", B: "B"} for day in DATES}
    periods = walk_forward(DATES, bars, members, protocol)
    result, daily, orders = experiment_001.evaluate(periods, bars, protocol)
    assert result["holding_periods"] == 2
    assert [row["date"] for row in daily] == DATES[3:8]
    assert all(row["filled"] for row in orders)
    assert result["scenarios"]["0"]["niftybees_proxy"]["total_return"] == pytest.approx(
        114 / 106 - 1
    )
    assert result["scenarios"]["25"]["momentum_volume"]["trades"] == 4
    assert (
        result["scenarios"]["25"]["momentum_volume"]["total_return"]
        < (result["scenarios"]["0"]["momentum_volume"]["total_return"])
    )
    assert result["confidence"]["momentum_volume_vs_momentum_only"]["ci_95"] is None
    values = [0.10, 0.03, -0.04, 0.002]
    baseline = [0.03, 0.01, 0.01, 0.01]
    first = confidence(values, baseline, protocol)
    assert first == confidence(values, baseline, protocol)
    assert first["ci_95"][0] < first["geometric_relative_return_per_period"] < first["ci_95"][1]


def test_diagnostic_keeps_missing_names_in_equal_weight_but_not_rank_ic(protocol):
    entry, mid, end = DATES[3:6]
    ranking = [Signal(key, score, 1, score) for key, score in [(A, 1), (B, 0.5), (C, 0)]]
    period = Period(
        DATES[2],
        [entry, mid, end],
        {A: "A", B: "B", C: "C"},
        {
            "momentum_only": ranking,
        },
    )
    bars = {
        entry: {A: bar(100), B: bar(100), C: bar(100)},
        mid: {A: bar(110), B: bar(95), C: bar(80)},
        end: {A: bar(120), B: bar(90)},
    }
    result, _, gaps = diagnose([period], bars, protocol, {}, {(end, C): "unverified"})
    assert result["equal_weight"]["gross"]["total_return"] == pytest.approx((1.2 + 0.9) / 3 - 1)
    fee = protocol.cost_bps / 10_000
    assert result["equal_weight"]["last_mark_net"]["total_return"] == pytest.approx(
        ((1.2 + 0.9) * (1 - fee) + 0.8) / (3 * (1 + fee)) - 1
    )
    assert result["rank_ic"]["mean"] == pytest.approx(1)
    assert result["coverage"]["observed_pairs"] == 2
    assert gaps[0]["isin"] == C[0]


def test_rejects_market_rows_not_linked_to_previous_session(tmp_path):
    path = tmp_path / "panel.parquet"
    pl.DataFrame(
        {
            "date": [DATES[2]],
            "decision_date": [DATES[0]],
            "status_observation_date": [DATES[0]],
            "membership_status": ["eligible"],
            "status_evidence_complete": [True],
            "isin": [A[0]],
            "exchange_instrument_id": [A[1]],
            "series": ["EQ"],
            "adjusted_open": [100.0],
            "adjusted_close": [100.0],
            "volume": [100],
            "turnover": [10_000.0],
            "adjustment_factor": [1.0],
        }
    ).write_parquet(path)
    with pytest.raises(ExperimentError, match="Invalid market-bar identity or timestamp"):
        experiment_001.load_bars(path, DATES[:3], 1)


def test_failed_fresh_gate_publishes_nothing(tmp_path, monkeypatch):
    def fail_gate(**kwargs):
        (kwargs["output_dir"] / "summary.json").write_text("{}")
        return {
            "verdict": "FAIL",
            "passed": False,
            "checks": [{"name": "audit", "passed": False, "detail": "bad evidence"}],
        }

    monkeypatch.setattr(experiment_001, "run_research_integrity_gate", fail_gate)
    bundle = tmp_path / "new" / "bundle"
    with pytest.raises(ExperimentError, match="Integrity gate failed: audit: bad evidence"):
        experiment_001.run_experiment(
            CONFIG,
            tmp_path / "no-panel",
            bundle,
            data_dir=tmp_path,
            archive_dir=tmp_path,
            status_path=tmp_path,
            actions_path=tmp_path,
            resolutions_path=tmp_path,
        )
    assert not bundle.parent.exists()


def test_rejects_membership_snapshot_not_bound_to_panel_summary(tmp_path):
    universe = tmp_path / "point_in_time_universe"
    path = universe / "year=2026" / f"decision_date={DATES[2]}.parquet"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"modified snapshot")
    (universe / "summary.json").write_text('{"output_sha256": {}}')
    with pytest.raises(ExperimentError, match="Decision membership SHA-256 mismatch"):
        experiment_001.load_members(tmp_path, DATES, [2])
