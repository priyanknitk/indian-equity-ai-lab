"""Cross liquidity admission and liquidity weighting on the frozen EXP-002-H dates."""

import csv
import json
import math
from datetime import date
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

from indian_equity_ai.data_quality.research_integrity import run_research_integrity_gate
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
    LONG_BOOK,
    LOOKBACK,
    Holding,
    Holdout,
    holdings,
    missing_marks,
)
from indian_equity_ai.research.historical_cadence import (
    BLOCKS,
    END,
    PANEL_DIR,
    START,
)
from indian_equity_ai.research.historical_cadence import (
    OUTPUT_DIR as FROZEN,
)
from indian_equity_ai.research.historical_cadence_benchmark import BROAD_NAME, COSTS
from indian_equity_ai.research.historical_cadence_benchmark import OUTPUT as BENCHMARK_RUN
from indian_equity_ai.research.historical_cadence_inputs import INPUT_DIR
from indian_equity_ai.research.momentum_volume import (
    Bar,
    ExperimentError,
    Identity,
    compounded,
    trade,
)
from indian_equity_ai.research.successor_exits import verify_successor_exits

OUTPUT = FROZEN.parent / "historical_universe_v1"
LIQUID_FLOOR = 1_000_000_000
BASE, WEIGHTED, LIQUID, BOTH = (
    "base_equal",
    "base_liquidity_weighted",
    "liquid_equal",
    "liquid_weighted",
)
BOOKS = (BASE, WEIGHTED, LIQUID, BOTH)


def weights(turnover: dict[Identity, float]) -> dict[str, dict[Identity, float]]:
    liquid = {key: value for key, value in turnover.items() if value >= LIQUID_FLOOR}
    if not liquid:
        raise ExperimentError("No names pass the fixed INR 1 billion turnover threshold")
    result = {}
    for book, universe, weighted in (
        (BASE, turnover, False),
        (WEIGHTED, turnover, True),
        (LIQUID, liquid, False),
        (BOTH, liquid, True),
    ):
        amounts = {key: math.sqrt(value) if weighted else 1.0 for key, value in universe.items()}
        total = math.fsum(amounts.values())
        result[book] = {key: value / total for key, value in amounts.items()}
    return result


def period_returns(allocations: dict, sleeves: dict) -> dict:
    return {
        book: {
            "return": math.fsum(
                weight * sleeves[key]["return"] for key, weight in positions.items()
            ),
            "names": len(positions),
            "effective_names": 1 / math.fsum(weight * weight for weight in positions.values()),
            "unresolved_budget": math.fsum(
                weight for key, weight in positions.items() if sleeves[key]["unresolved"]
            ),
        }
        for book, positions in allocations.items()
    }


def frozen_inputs(bundle: Path) -> dict:
    manifest = json.loads((bundle / "manifest.json").read_text())
    if any(
        sha256(bundle / name) != digest for name, digest in manifest["artifacts_sha256"].items()
    ):
        raise ExperimentError(f"Frozen bundle hash mismatch: {bundle}")
    return manifest


def exceptions(
    plans: list[Holding], bars: dict[date, dict[Identity, Bar]]
) -> tuple[set[tuple[date, Identity]], dict[tuple[date, Identity], float]]:
    source = json.loads((FROZEN / "mark_exceptions.json").read_text())
    by_decision = {str(plan.decision): plan for plan in plans}
    blocked, recoveries = set(), {}
    for row in source["rows"]:
        if row["book"] != LONG_BOOK:
            continue
        plan = by_decision[row["decision"]]
        day = date.fromisoformat(row["date"])
        identities = [identity for identity in plan.picks if identity[0] == row["isin"]]
        if len(identities) != 1 or day not in plan.opens:
            raise ExperimentError("Cannot map frozen mark exception to an exact holding")
        key = (day, identities[0])
        if row["reason"] == "unmodeled capital action at entry":
            blocked.add(key)
        else:
            i = plan.opens.index(day)
            if i == 0 or identities[0] not in bars[plan.opens[i - 1]]:
                raise ExperimentError("Frozen mark exception has no valid prior open")
            recoveries[key] = bars[plan.opens[i - 1]][identities[0]].open
    return blocked, recoveries


def render(result: dict) -> str:
    rows = [
        "# EXP-002-H follow-up: liquidity filter and weighting",
        "",
        f"Same 16 historical blocks and 20-session cadence. Integrity gate: **{result['gate']}**.",
        "",
        (
            "Cross the original INR 100m prior-20-session average daily turnover floor with an "
            "INR 1bn floor and use either equal weights or weights proportional to the square "
            "root of the same trailing turnover. Turnover is not capitalization. The filter "
            "and weighting are fixed for the whole run; no settings were swept."
        ),
        "",
        (
            "| Scenario | Original equal | Original weighted | High-liquidity equal | "
            "High-liquidity weighted | MONIFTY500 |"
        ),
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, summary in result["scenarios"].items():
        values = " | ".join(f"{summary['returns'][key]:.2%}" for key in (*BOOKS, BROAD_NAME))
        rows.append(f"| {name} | {values} |")
    rows.extend(
        [
            "",
            "### Change versus the matched baseline (percentage points)",
            "",
            (
                "| Scenario | Filter at equal weight | Weight within original universe | "
                "Weight within high-liquidity subset |"
            ),
            "|---|---:|---:|---:|",
        ]
    )
    for name, summary in result["scenarios"].items():
        values = " | ".join(f"{value * 100:+.2f}" for value in summary["effects"].values())
        rows.append(f"| {name} | {values} |")
    rows.extend(
        [
            "",
            "### Concentration and unresolved marks",
            "",
            "| Book | Mean holdings | Mean effective holdings | Mean starting weight with unverified mark |",
            "|---|---:|---:|---:|",
        ]
    )
    for book in BOOKS:
        stats = result["coverage"][book]
        rows.append(
            f"| {book} | {stats['names']:.0f} | {stats['effective_names']:.0f} | "
            f"{stats['unresolved_budget']:.2%} |"
        )
    rows.extend(
        [
            "",
            (
                "Effective holdings are `1 / sum(weight^2)`. Unverified weight is measured "
                "at the start of each block, not as a realized loss. Missing entries stay in cash; "
                "the zero and last-open recoveries are scenarios, not fills or bounds."
            ),
            "",
            (
                "This is an in-sample follow-up, not evidence of predictive alpha or a causal "
                "decomposition of the benchmark gap. No dividends or market-impact model. "
                "See [blocks](blocks.csv) and the [provenance manifest](manifest.json)."
            ),
            "",
        ]
    )
    return "\n".join(rows)


def run() -> None:
    if OUTPUT.exists():
        raise FileExistsError(OUTPUT)
    frozen = frozen_inputs(FROZEN)
    benchmark = frozen_inputs(BENCHMARK_RUN)
    frozen_hash = sha256(FROZEN / "manifest.json")
    if benchmark["frozen_manifest_sha256"] != frozen_hash:
        raise ExperimentError("Broad benchmark is not linked to the frozen historical run")
    with (BENCHMARK_RUN / "blocks.csv").open(newline="") as file:
        original = list(csv.DictReader(file))
    status = Path("data/reference/nse_mii_security_status_observations.csv")
    actions = INPUT_DIR / "corporate_actions.csv"
    resolutions = INPUT_DIR / "resolutions.csv"
    data = Path("data/raw")
    with TemporaryDirectory(prefix="exp-002-h-universe-gate-") as scratch:
        work = Path(scratch)
        gate = run_research_integrity_gate(
            status_path=status, actions_path=actions, resolutions_path=resolutions, output_dir=work
        )
        if not gate["passed"]:
            raise ExperimentError(f"Universe integrity gate failed: {gate['failed_checks']}")
        dates, evidence = verify_panel_inputs(PANEL_DIR, data, START, END, gate)
        for key in (
            "panel_sha256",
            "panel_summary_sha256",
            "reference_sha256",
            "source_partitions_sha256",
        ):
            if evidence[key] != frozen[key]:
                raise ExperimentError(f"Universe diagnostic does not match frozen input: {key}")
        holdout = Holdout(dates)
        bars = load_bars(PANEL_DIR / "eq_research_panel.parquet", dates, evidence["panel_rows"])
        members, membership_hashes = load_members(PANEL_DIR, dates[1:], list(holdout.decisions))
        membership_hash = fingerprint(membership_hashes)
        if membership_hash != frozen["membership_sha256"] or holdout.blocks != BLOCKS:
            raise ExperimentError("Frozen study membership or schedule differs")
        plans = [plan for plan in holdings(holdout, bars, members) if plan.book == LONG_BOOK]
        unresolved = {}
        successors = verify_successor_exits(
            missing_marks(plans, bars), bars, data, status, actions, unresolved=unresolved
        )
        blocked, recovery = exceptions(plans, bars)
        zero_recovery = dict.fromkeys(recovery, 0.0)
        calendar_index = {day: i for i, day in enumerate(dates)}
        rows = []
        for plan in plans:
            i = calendar_index[plan.decision]
            adv = {
                identity: mean(bars[day][identity].turnover for day in dates[i - LOOKBACK : i])
                for identity in plan.picks
            }
            allocations = weights(adv)
            for name, bps in COSTS.items():
                marks = recovery if "last-open" in name else zero_recovery
                sleeves = {}
                for identity in adv:
                    stop = next(
                        (
                            j + 1
                            for j, day in enumerate(plan.opens[1:], 1)
                            if (day, identity) in marks
                        ),
                        len(plan.opens),
                    )
                    ledger = trade(
                        plan.opens[:stop],
                        bars,
                        [identity],
                        1,
                        bps,
                        successors=successors,
                        mark_recoveries=marks,
                        blocked_entries=blocked,
                    )
                    sleeves[identity] = {
                        "return": compounded(ledger.returns),
                        "unresolved": ledger.fills[0] and identity not in ledger.exit_dates,
                    }
                books = period_returns(allocations, sleeves)
                (frozen_block,) = [
                    row
                    for row in original
                    if row["scenario"] == name
                    and row["entry_open"] == str(plan.opens[0])
                    and row["exit_open"] == str(plan.opens[-1])
                ]
                if not math.isclose(
                    books[BASE]["return"], float(frozen_block[LONG_BOOK]), rel_tol=0, abs_tol=1e-12
                ):
                    raise ExperimentError("Original universe did not exactly replay")
                rows.append(
                    {
                        "scenario": name,
                        "decision": plan.decision,
                        "entry_open": plan.opens[0],
                        "exit_open": plan.opens[-1],
                        BROAD_NAME: float(frozen_block[BROAD_NAME]),
                        **{
                            f"{book}_{metric}": value
                            for book, values in books.items()
                            for metric, value in values.items()
                        },
                    }
                )
        scenarios = {}
        for name in COSTS:
            selected = [row for row in rows if row["scenario"] == name]
            totals = {
                book: compounded([row[f"{book}_return"] for row in selected]) for book in BOOKS
            }
            scenarios[name] = {
                "returns": {
                    **totals,
                    BROAD_NAME: compounded([row[BROAD_NAME] for row in selected]),
                },
                "effects": {
                    "filter_equal_weight": totals[LIQUID] - totals[BASE],
                    "weight_original": totals[WEIGHTED] - totals[BASE],
                    "weight_high_liquidity": totals[BOTH] - totals[LIQUID],
                },
            }
        net = [row for row in rows if row["scenario"] == "25 bps, zero recovery"]
        report = {
            "gate": gate["verdict"],
            "scenarios": scenarios,
            "coverage": {
                book: {
                    key: mean(row[f"{book}_{key}"] for row in net)
                    for key in ("names", "effective_names", "unresolved_budget")
                }
                for book in BOOKS
            },
        }
        code = {
            path.relative_to(ROOT).as_posix(): sha256(path)
            for path in sorted([*ROOT.glob("src/**/*.py"), *ROOT.glob("tests/**/*.py")])
        }
        with TemporaryDirectory(dir=OUTPUT.parent) as stage:
            bundle = Path(stage) / "bundle"
            bundle.mkdir()
            (bundle / "integrity.json").write_bytes((work / "summary.json").read_bytes())
            _json(bundle / "results.json", report)
            _csv(bundle / "blocks.csv", rows)
            (bundle / "report.md").write_text(render(report), encoding="utf-8")
            _json(
                bundle / "manifest.json",
                {
                    **evidence,
                    "frozen_manifest_sha256": frozen_hash,
                    "benchmark_manifest_sha256": sha256(BENCHMARK_RUN / "manifest.json"),
                    "membership_sha256": membership_hash,
                    "high_liquidity_floor_inr": LIQUID_FLOOR,
                    "code_files_sha256": code,
                    "code_sha256": fingerprint(code),
                    "artifacts_sha256": {
                        path.name: sha256(path) for path in sorted(bundle.iterdir())
                    },
                },
            )
            bundle.rename(OUTPUT)
    print(OUTPUT / "report.md")


if __name__ == "__main__":
    run()
