"""Run the frozen, exploratory EXP-002-H cadence comparison."""

import json
import re
from datetime import date
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

import polars as pl

from indian_equity_ai.data_quality.research_integrity import run_research_integrity_gate
from indian_equity_ai.reference.corporate_actions import read_corporate_actions_csv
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
from indian_equity_ai.research.experiment_002 import (
    BENCHMARK,
    COST_BPS,
    LONG_BOOK,
    SHORT_BOOK,
    Holding,
    Holdout,
    evaluate,
    holdings,
    missing_marks,
)
from indian_equity_ai.research.historical_cadence_inputs import EXPORTS, INPUT_DIR
from indian_equity_ai.research.momentum_volume import Bar, ExperimentError, Identity, SuccessorExit
from indian_equity_ai.research.successor_exits import verify_successor_exits

START = date(2024, 7, 8)
END = date(2025, 11, 20)
ENTRY = date(2024, 8, 8)
TERMINAL = date(2025, 11, 21)
BLOCKS = 16
CAPITAL_CHANGE = re.compile(
    r"\b(?:split|sub[- ]?division|bonus|de[- ]?merger|consolidation)\b", re.IGNORECASE
)
PANEL_DIR = Path("data/research_inputs/exp_002_historical")
OUTPUT_DIR = Path("experiments/exp_002_rebalance_cadence/historical_v1")
PROTOCOL = OUTPUT_DIR.parent / "historical_protocol.md"


def account_for_exceptions(
    plans: list[Holding],
    bars: dict[date, dict[Identity, Bar]],
    successors: dict[tuple[date, Identity], SuccessorExit],
    unresolved: dict[tuple[date, Identity], str],
    by_symbol: set[tuple[date, str]],
    by_isin: set[tuple[date, str]],
) -> tuple[set[tuple[date, Identity]], dict[tuple[date, Identity], float], list[dict]]:
    blocked_entries = set()
    recoveries = {}
    evidence = []
    for plan in plans:
        entry = plan.opens[0]
        for identity, symbol in plan.picks.items():
            if identity not in bars[entry]:
                continue
            isin = identity[0]
            if (entry, symbol) in by_symbol or (entry, isin) in by_isin:
                blocked_entries.add((entry, identity))
                evidence.append(
                    {
                        "book": plan.book,
                        "decision": plan.decision,
                        "date": entry,
                        "isin": isin,
                        "reason": "unmodeled capital action at entry",
                    }
                )
                continue
            for prior, day in pairwise(plan.opens):
                key = (day, identity)
                capital_change = (day, symbol) in by_symbol or (day, isin) in by_isin
                if capital_change or key in unresolved:
                    recoveries[key] = bars[prior][identity].open
                    evidence.append(
                        {
                            "book": plan.book,
                            "decision": plan.decision,
                            "date": day,
                            "isin": isin,
                            "reason": "unmodeled capital action"
                            if capital_change
                            else unresolved[key],
                        }
                    )
                    break
                if key in successors:
                    break
    return blocked_entries, recoveries, evidence


def render(result: dict) -> str:
    lines = [
        "# EXP-002-H: Historical rebalance cadence",
        "",
        (
            f"**Exploratory, not the prospective holdout.** {BLOCKS} paired blocks, "
            f"{ENTRY} to {TERMINAL}. Integrity gate: **{result['gate']}**."
        ),
        "",
        (
            "| Scenario | 20-session | 5-session | NIFTYBEES | 20 vs 5 relative return | "
            "Paired 95% interval per block |"
        ),
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, row in result["scenarios"].items():
        books = row["compounded_net_returns"]
        pair = row["paired_20_vs_5"]
        lo, hi = pair["ci_95"]
        lines.append(
            f"| {name} | {books[LONG_BOOK]:.2%} | {books[SHORT_BOOK]:.2%} | "
            f"{books[BENCHMARK]:.2%} | {pair['compounded_relative_return']:.2%} | "
            f"[{lo:.2%}, {hi:.2%}] |"
        )
    lines.extend(
        [
            "",
            (
                f"Action evidence: {result['confirmed_split_bonus']} exact EQ events accepted by "
                "the panel. Share capital changes not modeled at the affected open are handled "
                "as mark exceptions, not assumed to be price losses."
            ),
            "",
            "| Book | Candidate slots | Cash entries | Unverified held marks | Verified BE exits |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for book, row in result["coverage"].items():
        lines.append(
            f"| {book} | {row['slots']:,} | {row['unfilled']:,} | {row['unverified']:,} | "
            f"{row['successors']:,} |"
        )
    lines.extend(
        [
            "",
            (
                "Identical dates, universe rules and cost assumptions. The zero/last-open scenarios "
                "are hypothetical mark recoveries, not executable exits or bounds. Because the books "
                "hold for different lengths, unresolved marks can affect them differently."
            ),
            "",
            (
                "Local observed calendar, ex-date actions only, no dividends or market-impact model, "
                "and one historical sample. No prospective dates or EXP-001 results were used in "
                "this comparison. See the [predeclared protocol](../historical_protocol.md) and "
                "[provenance manifest](manifest.json)."
            ),
            "",
        ]
    )
    return "\n".join(lines)


def run() -> None:
    if OUTPUT_DIR.exists():
        raise FileExistsError(OUTPUT_DIR)
    data_dir = Path("data/raw")
    status = Path("data/reference/nse_mii_security_status_observations.csv")
    actions = INPUT_DIR / "corporate_actions.csv"
    resolutions = INPUT_DIR / "resolutions.csv"
    with TemporaryDirectory(prefix="exp-002-h-gate-") as scratch:
        work = Path(scratch)
        gate = run_research_integrity_gate(
            status_path=status, actions_path=actions, resolutions_path=resolutions, output_dir=work
        )
        if not gate["passed"]:
            complaints = [
                f"{item['name']}: {item['detail']}" for item in gate["checks"] if not item["passed"]
            ]
            raise ExperimentError("Historical integrity gate failed: " + "; ".join(complaints))
        dates, evidence = verify_panel_inputs(PANEL_DIR, data_dir, START, END, gate)
        holdout = Holdout(dates)
        if holdout.blocks != BLOCKS or holdout.opens[0] != ENTRY or dates[-1] != TERMINAL:
            raise ExperimentError("Historical calendar differs from the fixed study window")
        bars = load_bars(PANEL_DIR / "eq_research_panel.parquet", dates, evidence["panel_rows"])
        members, membership_hashes = load_members(PANEL_DIR, dates[1:], list(holdout.decisions))
        plans = holdings(holdout, bars, members)
        unresolved = {}
        successors = verify_successor_exits(
            missing_marks(plans, bars), bars, data_dir, status, actions, unresolved=unresolved
        )
        summary = json.loads((PANEL_DIR / "summary.json").read_text())
        confirmed = {row["event_id"] for row in summary["resolved_action_market_evidence"]}
        uncertain = [
            action
            for action in read_corporate_actions_csv(actions)
            if ENTRY <= action.ex_date <= TERMINAL
            and action.series in {"EQ", "BE", None}
            and action.event_id not in confirmed
            and CAPITAL_CHANGE.search(action.purpose)
        ]
        blocked_entries, recovery, exceptions = account_for_exceptions(
            plans,
            bars,
            successors,
            unresolved,
            {(a.ex_date, a.symbol) for a in uncertain},
            {(a.ex_date, a.isin) for a in uncertain if a.isin},
        )
        scenarios, results, coverage = {}, [], {}
        terminal_marks = {key: 0.0 for key in recovery}
        for name, bps, marks in (
            ("25 bps, zero recovery", COST_BPS, terminal_marks),
            ("25 bps, last-open recovery", COST_BPS, recovery),
            ("0 bps, zero recovery", 0, terminal_marks),
        ):
            result, blocks, periods, orders = evaluate(
                holdout,
                plans,
                bars,
                successors,
                cost_bps=bps,
                mark_recoveries=marks,
                blocked_entries=blocked_entries,
            )
            del result["success"]  # Not the prospective decision criterion.
            scenarios[name] = result
            results.extend({"scenario": name, **row} for row in blocks)
            if not coverage:
                for book in (LONG_BOOK, SHORT_BOOK):
                    coverage[book] = {
                        "slots": sum(row["slots"] for row in periods if row["book"] == book),
                        "unfilled": sum(
                            row["unfilled_entries"] for row in periods if row["book"] == book
                        ),
                        "unverified": sum(
                            row["book"] == book
                            and row["reason"] != "unmodeled capital action at entry"
                            for row in exceptions
                        ),
                        "successors": sum(
                            row["book"] == book and row["exit_series"] == "BE" for row in orders
                        ),
                    }
        report = {
            "gate": gate["verdict"],
            "scenarios": scenarios,
            "confirmed_split_bonus": len(confirmed),
            "coverage": coverage,
        }
        with TemporaryDirectory(dir=OUTPUT_DIR.parent) as stage:
            bundle = Path(stage) / "bundle"
            bundle.mkdir()
            (bundle / "integrity.json").write_bytes((work / "summary.json").read_bytes())
            _json(bundle / "results.json", report)
            _csv(bundle / "blocks.csv", results)
            _json(bundle / "mark_exceptions.json", {"rows": exceptions})
            (bundle / "report.md").write_text(render(report), encoding="utf-8")
            code = {
                path.relative_to(ROOT).as_posix(): sha256(path)
                for path in sorted([*ROOT.glob("src/**/*.py"), *ROOT.glob("tests/**/*.py")])
            }
            _json(
                bundle / "manifest.json",
                {
                    **evidence,
                    "protocol_sha256": sha256(PROTOCOL),
                    "calendar": dates,
                    "polars": pl.__version__,
                    "membership_sha256": fingerprint(membership_hashes),
                    "code_sha256": fingerprint(code),
                    "code_files_sha256": code,
                    "action_exports_sha256": {
                        f"actions-{first}-{last}.json": (
                            sha256(INPUT_DIR / f"actions-{first}-{last}.json")
                        )
                        for first, last in EXPORTS
                    },
                    "artifacts_sha256": {
                        path.name: sha256(path) for path in sorted(bundle.iterdir())
                    },
                },
            )
            bundle.rename(OUTPUT_DIR)
    print(OUTPUT_DIR / "report.md")


if __name__ == "__main__":
    run()
