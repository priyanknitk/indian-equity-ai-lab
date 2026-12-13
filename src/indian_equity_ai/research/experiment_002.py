"""Pre-registered EXP-002 holdout: equal-weight rebalance cadence."""

import json
import math
import platform
import subprocess
from datetime import date, datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from zoneinfo import ZoneInfo

import polars as pl

from indian_equity_ai.data_quality.research_integrity import run_research_integrity_gate
from indian_equity_ai.reference.research_inputs import read_expected_session_dates
from indian_equity_ai.research.experiment_001 import (
    ROOT,
    _csv,
    _json,
    fingerprint,
    load_bars,
    load_members,
    sha256,
    verify_panel_inputs,
)
from indian_equity_ai.research.momentum_volume import (
    BENCHMARK,
    PROXY,
    Bar,
    ExperimentError,
    Identity,
    SuccessorExit,
    compounded,
    eligible_history,
    paired_confidence,
    trade,
)
from indian_equity_ai.research.successor_exits import verify_successor_exits

AFTER = date(2026, 12, 14)
LOOKBACK = 20
MIN_TURNOVER = 100_000_000
LONG, SHORT, BLOCKS = 20, 5, 24
SUBPERIODS = LONG // SHORT
COST_BPS = 25
BOOTSTRAP_SAMPLES, BOOTSTRAP_WIDTH, BOOTSTRAP_SEED = 5000, 3, 2002
LONG_BOOK, SHORT_BOOK = "equal_weight_20", "equal_weight_5"


class Holdout(NamedTuple):
    sessions: list[date]  # Panel decision dates plus the terminal open.

    @property
    def blocks(self) -> int:
        return (len(self.opens) - 1) // LONG

    @property
    def opens(self) -> list[date]:
        return self.sessions[LOOKBACK + 2 :]

    @property
    def decisions(self) -> range:
        # Indices in load_bars' calendar, which omits the first panel decision.
        return range(LOOKBACK, LOOKBACK + LONG * self.blocks, SHORT)


def schedule(calendar: list[date]) -> Holdout:
    """Fix the first decision/entry and terminal open without consulting market bars."""
    if any(a >= b for a, b in pairwise(calendar)):
        raise ExperimentError("The session calendar must be strictly increasing")
    anchor = next((i for i, day in enumerate(calendar) if day > AFTER), len(calendar))
    if anchor < LOOKBACK + 1:
        raise ExperimentError("Incomplete EXP-002 calendar: need 21 sessions before first decision")
    terminal = anchor + LONG * BLOCKS + 1
    if terminal >= len(calendar):
        raise ExperimentError("Incomplete EXP-002 calendar: need 24 blocks and the terminal open")
    return Holdout(calendar[anchor - LOOKBACK - 1 : terminal + 1])


class Holding(NamedTuple):
    book: str
    decision: date
    opens: list[date]
    picks: dict[Identity, str]


def holdings(
    holdout: Holdout,
    bars: dict[date, dict[Identity, Bar]],
    members: dict[date, dict[Identity, str]],
) -> list[Holding]:
    dates = holdout.sessions[1:]
    plans = []
    for i in holdout.decisions:
        day = dates[i]
        if day not in members:
            raise ExperimentError(f"Missing point-in-time membership on {day}")
        eligible = eligible_history(
            [bars[d] for d in dates[i - LOOKBACK : i + 1]],
            members[day],
            lookback=LOOKBACK,
            volume_sessions=LOOKBACK,
            min_average_turnover_inr=MIN_TURNOVER,
        )
        if not eligible:
            raise ExperimentError(f"No eligible names on scheduled decision {day}; cannot roll")
        picks = {identity: members[day][identity] for identity in sorted(eligible)}
        plans.append(Holding(SHORT_BOOK, day, dates[i + 1 : i + SHORT + 2], picks))
        if (i - LOOKBACK) % LONG == 0:
            plans.append(Holding(LONG_BOOK, day, dates[i + 1 : i + LONG + 2], picks))
    return plans


def missing_marks(
    plans: list[Holding], bars: dict[date, dict[Identity, Bar]]
) -> set[tuple[date, date, Identity, str]]:
    missing = set()
    for plan in plans:
        for identity, symbol in plan.picks.items():
            if identity not in bars[plan.opens[0]]:
                continue
            for prior, day in pairwise(plan.opens):
                if identity not in bars[day]:
                    missing.add((prior, day, identity, symbol))
                    break
    return missing


def evaluate(
    holdout: Holdout,
    plans: list[Holding],
    bars: dict[date, dict[Identity, Bar]],
    successors: dict[tuple[date, Identity], SuccessorExit],
    *,
    cost_bps: int = COST_BPS,
    mark_recoveries: dict[tuple[date, Identity], float] | None = None,
    blocked_entries: set[tuple[date, Identity]] | None = None,
) -> tuple[dict, list[dict], list[dict], list[dict]]:
    opens = holdout.opens
    blocks_count = holdout.blocks
    by_book = {book: [p for p in plans if p.book == book] for book in (LONG_BOOK, SHORT_BOOK)}
    for book, width in ((LONG_BOOK, LONG), (SHORT_BOOK, SHORT)):
        if (
            [p.opens for p in by_book[book]]
            != [opens[i : i + width + 1] for i in range(0, LONG * blocks_count, width)]
            or len(opens) != LONG * blocks_count + 1
            or blocks_count < 1
        ):
            raise ExperimentError("Incomplete or misaligned EXP-002 comparison schedule")

    proxy = trade(opens, bars, [PROXY], 1, cost_bps, require_entry=True)
    returns: dict[str, list[float]] = {book: [] for book in by_book}
    periods, orders = [], []
    for plan in plans:
        ledger = trade(
            plan.opens,
            bars,
            list(plan.picks),
            len(plan.picks),
            cost_bps,
            successors=successors,
            mark_recoveries=mark_recoveries,
            blocked_entries=blocked_entries,
        )
        net = compounded(ledger.returns)
        returns[plan.book].append(net)
        periods.append(
            {
                "book": plan.book,
                "decision": plan.decision,
                "entry_open": plan.opens[0],
                "exit_open": plan.opens[-1],
                "slots": len(plan.picks),
                "unfilled_entries": ledger.fills.count(False),
                "net_return": net,
                "turnover_per_starting_nav": ledger.turnover,
                "fees_per_starting_nav": ledger.fees,
            }
        )
        for identity, filled in zip(plan.picks, ledger.fills, strict=True):
            exit_day = ledger.exit_dates.get(identity)
            successor = successors.get((exit_day, identity))
            orders.append(
                {
                    "book": plan.book,
                    "decision": plan.decision,
                    "entry_open": plan.opens[0],
                    "isin": identity[0],
                    "instrument_id": identity[1],
                    "symbol": plan.picks[identity],
                    "filled": filled,
                    "exit_open": exit_day,
                    "exit_series": (
                        successor.identity[2] if successor else ("EQ" if filled else None)
                    ),
                    "successor_instrument_id": successor.identity[1] if successor else None,
                    "successor_source_row_sha256": successor.source_row_sha256
                    if successor
                    else None,
                }
            )

    blocks = [
        {
            "block": i + 1,
            "entry_open": opens[i * LONG],
            "exit_open": opens[(i + 1) * LONG],
            LONG_BOOK: returns[LONG_BOOK][i],
            SHORT_BOOK: compounded(returns[SHORT_BOOK][i * SUBPERIODS : (i + 1) * SUBPERIODS]),
            BENCHMARK: compounded(proxy.returns[i * LONG : (i + 1) * LONG]),
        }
        for i in range(blocks_count)
    ]
    series = {book: [row[book] for row in blocks] for book in (LONG_BOOK, SHORT_BOOK, BENCHMARK)}
    if any(not math.isfinite(r) or r <= -1 for values in series.values() for r in values):
        raise ExperimentError("Invalid EXP-002 comparison return")
    totals = {book: compounded(values) for book, values in series.items()}
    excess = totals[LONG_BOOK] - totals[BENCHMARK]
    comparison = paired_confidence(
        series[LONG_BOOK],
        series[SHORT_BOOK],
        min_periods=blocks_count,
        block_periods=BOOTSTRAP_WIDTH,
        samples=BOOTSTRAP_SAMPLES,
        seed=BOOTSTRAP_SEED,
    )
    ci = comparison["ci_95"]
    return (
        {
            "blocks": blocks_count,
            "entry_open": opens[0],
            "exit_open": opens[-1],
            "compounded_net_returns": totals,
            "compounded_net_excess_vs_niftybees": excess,
            "paired_20_vs_5": comparison,
            "success": excess > 0 and ci is not None and ci[0] > 0,
        },
        blocks,
        periods,
        orders,
    )


def run_experiment(
    calendar_path: Path,
    panel_dir: Path,
    output_dir: Path,
    *,
    data_dir: Path,
    archive_dir: Path,
    status_path: Path,
    actions_path: Path,
    resolutions_path: Path,
) -> dict:
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"Experiment bundle already exists: {output_dir}")
    calendar_hash = sha256(calendar_path)
    holdout = schedule(read_expected_session_dates(calendar_path))
    start, end, terminal = holdout.sessions[0], *holdout.sessions[-2:]
    if terminal >= datetime.now(ZoneInfo("Asia/Kolkata")).date():
        raise ExperimentError(f"Incomplete EXP-002 holdout: wait until after {terminal} IST")
    panel_summary = json.loads((panel_dir / "summary.json").read_text(encoding="utf-8"))
    if (
        panel_summary["start"] != start.isoformat()
        or panel_summary["end"] != end.isoformat()
        or panel_summary["decision_dates"] != [d.isoformat() for d in holdout.sessions[:-1]]
    ):
        raise ExperimentError(
            f"Incomplete or mismatched EXP-002 panel: need decisions {start} through {end}, "
            f"plus the {terminal} terminal open"
        )

    with TemporaryDirectory(prefix=".exp-002-checks-", dir=Path.cwd()) as scratch:
        work = Path(scratch)
        gate = run_research_integrity_gate(
            data_dir=data_dir,
            archive_dir=archive_dir,
            status_path=status_path,
            actions_path=actions_path,
            resolutions_path=resolutions_path,
            output_dir=work,
            work_dir=work,
        )
        if gate.get("verdict") not in {"PASS", "PASS_WITH_WARNINGS"} or not gate.get("passed"):
            raise ExperimentError(f"Integrity gate failed: {gate['failed_checks']}")
        dates, evidence = verify_panel_inputs(panel_dir, data_dir, start, end, gate)
        if dates != holdout.sessions:
            raise ExperimentError(
                "Verified panel does not cover the exact holdout session calendar"
            )
        bars = load_bars(panel_dir / "eq_research_panel.parquet", dates, evidence["panel_rows"])
        members, membership_hashes = load_members(panel_dir, dates[1:], list(holdout.decisions))
        plans = holdings(holdout, bars, members)
        successors = verify_successor_exits(
            missing_marks(plans, bars), bars, data_dir, status_path, actions_path
        )
        result, blocks, periods, orders = evaluate(holdout, plans, bars, successors)
        if sha256(calendar_path) != calendar_hash or any(
            sha256(path) != gate["input_hashes"][key]
            for key, path in {
                "status_observations": status_path,
                "corporate_actions": actions_path,
                "identity_resolutions": resolutions_path,
            }.items()
        ):
            raise ExperimentError("EXP-002 calendar or reference input changed during the run")
        code = {
            path.relative_to(ROOT).as_posix(): sha256(path)
            for path in sorted([*ROOT.glob("src/**/*.py"), *ROOT.glob("tests/**/*.py")])
        }
        evidence.update(
            {
                "calendar_sha256": calendar_hash,
                "sessions": holdout.sessions,
                "membership_files_sha256": membership_hashes,
                "membership_sha256": fingerprint(membership_hashes),
                "code_files_sha256": code,
                "code_sha256": fingerprint(code),
                "git_head": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
                ).strip(),
                "python": platform.python_version(),
                "polars": pl.__version__,
            }
        )
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".exp-002-", dir=output_dir.parent) as stage:
            bundle = Path(stage) / "bundle"
            bundle.mkdir()
            (bundle / "integrity.json").write_bytes((work / "summary.json").read_bytes())
            _json(
                bundle / "results.json",
                {
                    "experiment_id": "EXP-002",
                    "protocol_version": 1,
                    "cost_bps": COST_BPS,
                    "bootstrap": {
                        "samples": BOOTSTRAP_SAMPLES,
                        "block_length": BOOTSTRAP_WIDTH,
                        "seed": BOOTSTRAP_SEED,
                    },
                    **result,
                },
            )
            _csv(bundle / "blocks.csv", blocks)
            _csv(bundle / "periods.csv", periods)
            _csv(bundle / "orders.csv", orders)
            (bundle / "report.md").write_text(render(result, gate["verdict"]), encoding="utf-8")
            _json(
                bundle / "manifest.json",
                {
                    "schema_version": 1,
                    **evidence,
                    "artifacts_sha256": {p.name: sha256(p) for p in sorted(bundle.iterdir())},
                },
            )
            if output_dir.exists() or output_dir.is_symlink():
                raise FileExistsError(f"Experiment bundle already exists: {output_dir}")
            bundle.rename(output_dir)
    return result


def render(result: dict, verdict: str) -> str:
    lo, hi = result["paired_20_vs_5"]["ci_95"]
    lines = [
        "# EXP-002 — Equal-weight rebalance cadence",
        "",
        (
            f"Integrity gate: **{verdict}**. Opens: **{result['entry_open']}** to "
            f"**{result['exit_open']}**, {result['blocks']} complete blocks."
        ),
        "",
        "Compounded net returns (25 bps per buy/sell):",
        *(f"- {book}: {value:.2%}" for book, value in result["compounded_net_returns"].items()),
        "",
        f"20-session net excess vs NIFTYBEES: {result['compounded_net_excess_vs_niftybees']:.2%}.",
        (
            f"Paired 95% interval vs five-session equal weight: [{lo:.2%}, {hi:.2%}] "
            "geometric relative return per 20-session block."
        ),
        f"Pre-registered success criteria met: **{'yes' if result['success'] else 'no'}**.",
        "",
        (
            "Unverified held marks abort the whole experiment. Verified EQ-to-BE exits "
            "are sell-only. Returns are price-only, with no claim of live execution."
        ),
    ]
    return "\n".join(lines) + "\n"
