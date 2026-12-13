import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from indian_equity_ai.research import experiment_002 as exp
from indian_equity_ai.research.momentum_volume import (
    BENCHMARK,
    PROXY,
    Bar,
    ExperimentError,
    SuccessorExit,
)

STOCK = ("INE000000001", "11", "EQ")
OTHER = ("INE000000002", "12", "EQ")


def calendar():
    return [date(2026, 10, 1) + timedelta(days=i) for i in range(850)]


def panel(holdout, growth=1.001):
    bars = {
        day: {
            STOCK: Bar(100 * growth**i, 100 * growth**i, 10, 100_000_000, 1),
            PROXY: Bar(100, 100, 10, 100_000_000, 1),
            OTHER: Bar(10, 10, 10, 99_999_999, 1),
        }
        for i, day in enumerate(holdout.sessions[1:])
    }
    members = {
        holdout.sessions[1:][i]: {STOCK: "STOCK", PROXY: "NIFTYBEES", OTHER: "LOWTURN"}
        for i in holdout.decisions
    }
    return bars, members


def test_schedule_uses_first_eligible_close_and_exact_nested_open_boundaries():
    sessions = calendar()
    # A missing date in the supplied actual-session calendar is not synthesized.
    sessions.remove(date(2026, 12, 15))
    holdout = exp.schedule(sessions)
    bars, members = panel(holdout)
    plans = exp.holdings(holdout, bars, members)
    short = [plan for plan in plans if plan.book == exp.SHORT_BOOK]
    long = [plan for plan in plans if plan.book == exp.LONG_BOOK]
    assert len(long) == 24
    assert len(short) == 96
    assert long[0].decision == date(2026, 12, 16)
    assert long[0].opens[0] == date(2026, 12, 17)
    assert long[-1].opens[-1] == holdout.opens[-1]
    for i, plan in enumerate(long):
        nested = short[4 * i : 4 * (i + 1)]
        assert plan.opens == nested[0].opens + [day for p in nested[1:] for day in p.opens[1:]]
        assert plan.picks == nested[0].picks == {STOCK: "STOCK"}
    members[long[0].decision] = {}
    with pytest.raises(ExperimentError, match="cannot roll"):
        exp.holdings(holdout, bars, members)


@pytest.mark.parametrize("growth, success", [(1.0, False), (1.001, True)])
def test_compounds_short_subperiods_and_benchmark_without_extra_boundary_fees(growth, success):
    holdout = exp.schedule(calendar())
    bars, members = panel(holdout, growth)
    plans = exp.holdings(holdout, bars, members)
    result, blocks, _, _ = exp.evaluate(holdout, plans, bars, {})

    round_trip = (1 - 0.0025) / (1 + 0.0025)
    assert blocks[0][exp.LONG_BOOK] == pytest.approx(growth**20 * round_trip - 1)
    assert blocks[0][exp.SHORT_BOOK] == pytest.approx(growth**20 * round_trip**4 - 1)
    assert blocks[1][BENCHMARK] == pytest.approx(0)
    assert result["compounded_net_returns"][BENCHMARK] == pytest.approx(round_trip - 1)
    assert result["compounded_net_excess_vs_niftybees"] == pytest.approx(
        growth**480 * round_trip**24 - round_trip
    )
    assert result["paired_20_vs_5"]["ci_95"] == pytest.approx([round_trip**-3 - 1] * 2)
    assert result["success"] is success


def test_common_missing_mark_policy_and_unfilled_entry_cash():
    holdout = exp.schedule(calendar())
    bars, members = panel(holdout)
    entry, mark, missing, *_ = holdout.opens
    # The other name qualifies but has no eligible entry bar; its budget remains in cash.
    for day, book in bars.items():
        if day < entry:
            book[OTHER] = book[OTHER]._replace(turnover=100_000_000)
    fallback = ("INE000000003", "13", "EQ")
    for book in bars.values():
        book[fallback] = Bar(20, 20, 10, 100_000_000, 1)
    for day, group in members.items():
        if day >= entry:
            group[fallback] = "FALLBACK"
    bars[entry].pop(OTHER)
    bars[missing].pop(STOCK)
    plans = exp.holdings(holdout, bars, members)
    assert exp.missing_marks(plans, bars) == {(mark, missing, STOCK, "STOCK")}
    with pytest.raises(ExperimentError, match="Missing held identity open"):
        exp.evaluate(holdout, plans, bars, {})
    successor = SuccessorExit(mark, (STOCK[0], "111", "BE"), "STOCK", 110, 110, "source")
    _, _, periods, orders = exp.evaluate(holdout, plans, bars, {(missing, STOCK): successor})
    expected = 0.5 * ((110 / bars[entry][STOCK].open) * (1 - 0.0025) / (1 + 0.0025) - 1)
    assert [p["net_return"] for p in periods[:2]] == pytest.approx([expected, expected])
    entry_orders = [o for o in orders if o["entry_open"] == entry]
    assert [o["exit_open"] for o in entry_orders if o["exit_series"] == "BE"] == [missing] * 2
    assert sum(not o["filled"] for o in entry_orders) == 2


def test_runner_stops_incomplete_before_gate_and_publishes_only_after_integrity(
    tmp_path, monkeypatch
):
    sessions = calendar()
    holdout = exp.schedule(sessions)
    bars, members = panel(holdout)
    calendar_path = tmp_path / "sessions.txt"
    panel_dir = tmp_path / "panel"
    panel_dir.mkdir()
    output = tmp_path / "result"
    args = {f"{key}_path": tmp_path / key for key in ("status", "actions", "resolutions")}
    for path in args.values():
        path.write_text(path.name)

    monkeypatch.setattr(exp, "datetime", SimpleNamespace(now=lambda _: datetime(2026, 12, 14)))
    calendar_path.write_text("\n".join(map(str, sessions)))
    with pytest.raises(ExperimentError, match="wait until after"):
        exp.run_experiment(
            calendar_path, panel_dir, output, data_dir=tmp_path, archive_dir=tmp_path, **args
        )
    assert not output.exists()

    monkeypatch.setattr(exp, "datetime", SimpleNamespace(now=lambda _: datetime(2035, 1, 1)))
    summary = panel_dir / "summary.json"
    metadata = {
        "start": holdout.sessions[0].isoformat(),
        "end": holdout.sessions[-2].isoformat(),
        "decision_dates": [d.isoformat() for d in holdout.sessions[:-1]],
    }
    calls = []

    def gate(**paths):
        calls.append("gate")
        result = {
            "verdict": "FAIL",
            "passed": False,
            "failed_checks": ["test fail"],
            "input_hashes": {
                key: exp.sha256(paths[path_key])
                for key, path_key in {
                    "status_observations": "status_path",
                    "corporate_actions": "actions_path",
                    "identity_resolutions": "resolutions_path",
                }.items()
            },
        }
        if len(calls) > 1:
            result.update(verdict="PASS", passed=True, failed_checks=[])
        (paths["output_dir"] / "summary.json").write_text(json.dumps(result))
        return result

    monkeypatch.setattr(exp, "run_research_integrity_gate", gate)
    summary.write_text(json.dumps({**metadata, "decision_dates": metadata["decision_dates"][:-1]}))
    with pytest.raises(ExperimentError, match="Incomplete or mismatched"):
        exp.run_experiment(
            calendar_path, panel_dir, output, data_dir=tmp_path, archive_dir=tmp_path, **args
        )
    assert not calls
    assert not output.exists()

    summary.write_text(json.dumps(metadata))
    with pytest.raises(ExperimentError, match="Integrity gate failed"):
        exp.run_experiment(
            calendar_path, panel_dir, output, data_dir=tmp_path, archive_dir=tmp_path, **args
        )
    assert not output.exists()

    monkeypatch.setattr(
        exp, "verify_panel_inputs", lambda *args: (holdout.sessions, {"panel_rows": 1})
    )
    monkeypatch.setattr(exp, "load_bars", lambda *args: bars)
    monkeypatch.setattr(exp, "load_members", lambda *args: (members, {"file": "digest"}))
    with monkeypatch.context() as staging:

        def fail_write(*args):
            raise OSError("disk error writing CSV")

        staging.setattr(exp, "_csv", fail_write)
        with pytest.raises(OSError, match="disk error"):
            exp.run_experiment(
                calendar_path, panel_dir, output, data_dir=tmp_path, archive_dir=tmp_path, **args
            )
    assert not output.exists()
    result = exp.run_experiment(
        calendar_path, panel_dir, output, data_dir=tmp_path, archive_dir=tmp_path, **args
    )
    assert result["success"]
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["calendar_sha256"] == exp.sha256(calendar_path)
    assert manifest["artifacts_sha256"] == {
        path.name: exp.sha256(path) for path in output.iterdir() if path.name != "manifest.json"
    }


def test_schedule_refuses_even_one_missing_terminal_open():
    sessions = calendar()
    terminal = exp.schedule(sessions).opens[-1]
    with pytest.raises(ExperimentError, match="24 blocks and the terminal open"):
        exp.schedule([day for day in sessions if day < terminal])
