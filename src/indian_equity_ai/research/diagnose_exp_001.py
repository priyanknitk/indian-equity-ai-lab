"""Run an integrity-gated, in-sample follow-up to the frozen EXP-001 run."""

import argparse
import csv
import json
import tempfile
import tomllib
from dataclasses import replace
from datetime import date
from itertools import accumulate, pairwise
from operator import mul
from pathlib import Path
from statistics import mean, median

import polars as pl

from indian_equity_ai.data_quality.research_integrity import run_research_integrity_gate
from indian_equity_ai.research.experiment_001 import (
    ROOT,
    _csv,
    _json,
    fingerprint,
    load_bars,
    load_members,
    schedule,
    sha256,
    verify_panel,
)
from indian_equity_ai.research.momentum_volume import (
    STRATEGIES,
    Bar,
    ExperimentError,
    Identity,
    Period,
    Protocol,
    SuccessorExit,
    compounded,
    confidence,
    metrics,
    trade,
    walk_forward,
)
from indian_equity_ai.research.successor_exits import load_successor_exits

EXPERIMENT = Path("experiments/exp_001_momentum_volume")
MOMENTUM = STRATEGIES[1]


def stressed_nav(
    dates: list[date],
    bars: dict[date, dict[Identity, Bar]],
    identity: Identity,
    missing: date,
    cost_bps: int,
    recovery: float,
) -> list[float]:
    """Unverified marks receive explicit stress values, never simulated fills."""
    entry_price = bars[dates[0]][identity].open
    units = 1 / ((1 + cost_bps / 10_000) * entry_price)
    last = units * entry_price
    nav = []
    for day in dates[1:]:
        if day < missing:
            last = units * bars[day][identity].open
        elif day == missing:
            last *= recovery
        nav.append(last)
    return nav


def diagnose(
    periods: list[Period],
    bars: dict[date, dict[Identity, Bar]],
    protocol: Protocol,
    successors: dict[tuple[date, Identity], SuccessorExit],
    unresolved: dict[tuple[date, Identity], str],
) -> tuple[dict, list[dict], list[dict]]:
    bps = protocol.cost_bps
    daily: dict[str, list[float]] = {k: [] for k in ("gross", "net", "last_mark_net")}
    period_rows, gaps = [], []
    for period in periods:
        candidates = period.rankings[MOMENTUM]
        window = period.dates
        values = {key: [] for key in daily}
        pairs, unfilled, exit_count = [], 0, 0
        for signal in candidates:
            identity = signal.identity
            missing = next((day for day in window[1:] if (day, identity) in unresolved), None)
            filled = identity in bars[window[0]]
            if filled and missing is not None:
                gross = stressed_nav(window, bars, identity, missing, 0, 0)
                net = stressed_nav(window, bars, identity, missing, bps, 0)
                last = stressed_nav(window, bars, identity, missing, bps, 1)
                gaps.append(
                    {
                        "decision": period.decision,
                        "date": missing,
                        "isin": identity[0],
                        "instrument_id": identity[1],
                        "symbol": period.members[identity],
                        "reason": unresolved[missing, identity],
                    }
                )
            else:
                gross_trade = trade(window, bars, [identity], 1, 0, successors=successors)
                net_trade = trade(window, bars, [identity], 1, bps, successors=successors)
                gross = list(accumulate((1 + value for value in gross_trade.returns), mul))
                net = list(accumulate((1 + value for value in net_trade.returns), mul))
                last = net
                if filled:
                    exit_count += (net_trade.exit_dates[identity], identity) in successors
                    pairs.append((signal.score, gross[-1] - 1, identity))
                else:
                    unfilled += 1
            for key, path in zip(values, (gross, net, last), strict=True):
                values[key].append(path)
        period_returns = {}
        for key, paths in values.items():
            nav = [1.0, *map(mean, zip(*paths, strict=True))]
            daily[key].extend(b / a - 1 for a, b in pairwise(nav))
            period_returns[key] = nav[-1] - 1
        pairs.sort(key=lambda row: (row[0], row[2]))
        frame = pl.DataFrame({"signal": [x[0] for x in pairs], "outcome": [x[1] for x in pairs]})
        ic = (
            frame.select(
                pl.corr(pl.col("signal").rank("average"), pl.col("outcome").rank("average"))
            ).item()
            if (frame["signal"].n_unique() > 1 and frame["outcome"].n_unique() > 1)
            else None
        )
        quintiles = {
            f"q{i + 1}_gross": (
                mean(row[1] for row in group)
                if (group := pairs[len(pairs) * i // 5 : len(pairs) * (i + 1) // 5])
                else None
            )
            for i in range(5)
        }
        period_rows.append(
            {
                "decision": period.decision,
                "entry_open": window[0],
                "exit_open": window[-1],
                "candidates": len(candidates),
                "observed_pairs": len(pairs),
                "unfilled_entries": unfilled,
                "unverified_exits": len(candidates) - len(pairs) - unfilled,
                "verified_successor_exits": exit_count,
                "rank_ic": ic,
                **period_returns,
                **quintiles,
            }
        )
    ics = [row["rank_ic"] for row in period_rows if row["rank_ic"] is not None]
    quintiles = {
        key: mean(values)
        if (values := [row[key] for row in period_rows if row[key] is not None])
        else None
        for key in (f"q{i}_gross" for i in range(1, 6))
    }
    return (
        {
            "periods": len(periods),
            "coverage": {
                key: sum(row[key] for row in period_rows)
                for key in (
                    "candidates",
                    "observed_pairs",
                    "unfilled_entries",
                    "unverified_exits",
                    "verified_successor_exits",
                )
            },
            "rank_ic": {
                "periods": len(ics),
                "mean": mean(ics) if ics else None,
                "median": median(ics) if ics else None,
                "positive_fraction": mean(ic > 0 for ic in ics) if ics else None,
            },
            "mean_gross_quintile_returns": quintiles,
            "equal_weight": {key: metrics(returns) for key, returns in daily.items()},
        },
        period_rows,
        gaps,
    )


def add_frozen_comparisons(
    result: dict, rows: list[dict], frozen_dir: Path, protocol: Protocol
) -> None:
    original = json.loads((frozen_dir / "results.json").read_text())
    prior_net = original["scenarios"][str(protocol.cost_bps)]
    prior_gross = original["scenarios"]["0"]
    with (frozen_dir / "daily.csv").open(newline="") as handle:
        data = list(csv.DictReader(handle))
    holding = protocol.holding_sessions
    expected = [rows[0]["entry_open"], *(row["exit_open"] for row in rows)]
    if [str(day) for day in expected] != [row["date"] for row in data[::holding]]:
        raise ExperimentError("Diagnostic windows do not match the frozen EXP-001 ledger")
    result["frozen_books"] = {
        key: {"gross": prior_gross[key]["total_return"], "net": prior_net[key]["total_return"]}
        for key in prior_net
    }
    momentum_returns = [
        compounded([float(row[f"{MOMENTUM}_return"]) for row in data[i : i + holding]])
        for i in range(1, len(data), holding)
    ]
    result["momentum_vs_equal_weight_net"] = confidence(
        momentum_returns, [row["net"] for row in rows], protocol
    )


def render(result: dict, gate_verdict: str) -> str:
    def pct(value: float | None) -> str:
        return f"{value:.2%}" if value is not None else "n/a"

    coverage = result["coverage"]
    ic = result["rank_ic"]
    values = result["mean_gross_quintile_returns"]
    paired = result["momentum_vs_equal_weight_net"]
    ic_text = (
        f"Across {ic['periods']} decisions with a defined Spearman rank correlation, the mean "
        f"was **{ic['mean']:+.3f}**, median **{ic['median']:+.3f}**, and "
        f"**{pct(ic['positive_fraction'])}** were positive."
        if ic["periods"]
        else "No period had a defined Spearman rank correlation."
    )
    lines = [
        "# EXP-001 diagnostics: universe, concentration, and rank quality",
        "",
        (
            f"Exploratory replay of all {result['periods']} original holding periods. The original "
            "strategy and results were not changed. This is not a new holdout."
        ),
        "",
        "| Portfolio | Gross | Net |",
        "|---|---:|---:|",
    ]
    for name, row in result["frozen_books"].items():
        lines.append(f"| {name} | {pct(row['gross'])} | {pct(row['net'])} |")
    books = result["equal_weight"]
    lines.extend(
        [
            (
                f"| Same-universe equal weight | {pct(books['gross']['total_return'])} | "
                f"{pct(books['net']['total_return'])} |"
            ),
            "",
            (
                "Every decision-eligible name with complete features received the same budget. "
                "The clock, fees, and verified successor exits match EXP-001. The main comparison "
                "writes unverified positions down to zero on the first missing open; the last-mark "
                f"stress instead freezes the prior open and returns {pct(books['last_mark_net']['total_return'])} "
                "net. Neither imputes a trade or establishes a bound on achievable returns."
            ),
            "",
            (
                f"Momentum-only compounded net excess versus equal weight: "
                f"**{pct(paired['compounded_relative_return'])}**."
            ),
            "",
            "## Did higher momentum ranks predict better returns?",
            "",
            ic_text,
            "",
            "| Momentum quintile | Mean gross holding-period return |",
            "|---|---:|",
            *[f"| Q{i} | {pct(values[f'q{i}_gross'])} |" for i in range(1, 6)],
            "",
            (
                "Q1 is lowest momentum; Q5 is highest. Rank diagnostics use observed outcomes only, "
                "including verified early-exit proceeds held as cash. Groups are sized within each "
                "decision and averaged across decisions. Outcomes are not independent across names."
            ),
            "",
            (
                f"Coverage: **{coverage['observed_pairs']:,} / {coverage['candidates']:,}** "
                f"candidate-periods observed; {coverage['unfilled_entries']} unfilled entries, "
                f"{coverage['unverified_exits']} unverified exits, and "
                f"{coverage['verified_successor_exits']} verified successor exits. "
                "Omitting unresolved outcomes can bias the rank diagnostics."
            ),
            "",
            (
                f"Fresh integrity gate: **{gate_verdict}**. See [manifest](manifest.json) for input and "
                "artifact hashes, [periods](periods.csv) for timing and cross-sectional diagnostics, "
                "and [unverified exits](unverified_exits.json) for mark exceptions."
            ),
            "",
        ]
    )
    return "\n".join(lines)


def run(args: argparse.Namespace) -> None:
    if args.output_dir.exists():
        raise FileExistsError(f"Diagnostic output already exists: {args.output_dir}")
    protocol = Protocol(**tomllib.loads(args.config.read_text()))
    frozen_path = args.frozen_dir / "manifest.json"
    frozen = json.loads(frozen_path.read_text())
    if sha256(args.config) != frozen["config_sha256"] or any(
        sha256(args.frozen_dir / name) != digest
        for name, digest in frozen["artifacts_sha256"].items()
    ):
        raise ExperimentError("Frozen EXP-001 configuration or artifacts do not match their hashes")
    with tempfile.TemporaryDirectory(prefix="exp-001-diagnostics-") as work:
        gate = run_research_integrity_gate(
            data_dir=args.data_dir,
            archive_dir=args.archive_dir,
            status_path=args.status,
            actions_path=args.actions,
            resolutions_path=args.resolutions,
            output_dir=Path(work),
        )
        if gate.get("verdict") not in {"PASS", "PASS_WITH_WARNINGS"} or not gate.get("passed"):
            raise ExperimentError(f"Integrity gate failed: {gate['failed_checks']}")
        dates, evidence = verify_panel(args.panel_dir, args.data_dir, protocol, gate)
        bars = load_bars(
            args.panel_dir / "eq_research_panel.parquet", dates, evidence["panel_rows"]
        )
        dates = dates[1:]
        members, membership_hashes = load_members(args.panel_dir, dates, schedule(dates, protocol))
        evidence["membership_sha256"] = fingerprint(membership_hashes)
        if any(
            evidence[key] != frozen[key]
            for key in (
                "panel_sha256",
                "panel_summary_sha256",
                "source_partitions_sha256",
                "reference_sha256",
                "membership_sha256",
            )
        ):
            raise ExperimentError("Diagnostic inputs differ from the frozen EXP-001 run")
        periods = walk_forward(dates, bars, members, protocol)
        unresolved = {}
        successors = load_successor_exits(
            periods,
            bars,
            replace(protocol, positions=max(len(p.rankings[MOMENTUM]) for p in periods)),
            args.data_dir,
            args.status,
            args.actions,
            unresolved=unresolved,
        )
        result, rows, gaps = diagnose(periods, bars, protocol, successors, unresolved)
        add_frozen_comparisons(result, rows, args.frozen_dir, protocol)
        code = {
            path.relative_to(ROOT).as_posix(): sha256(path)
            for path in sorted([*ROOT.glob("src/**/*.py"), *ROOT.glob("tests/**/*.py")])
        }
        args.output_dir.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=args.output_dir.parent) as stage:
            bundle = Path(stage) / "bundle"
            bundle.mkdir()
            (bundle / "integrity.json").write_bytes((Path(work) / "summary.json").read_bytes())
            _json(bundle / "results.json", result)
            _json(bundle / "unverified_exits.json", {"rows": gaps})
            _csv(bundle / "periods.csv", rows)
            (bundle / "report.md").write_text(render(result, gate["verdict"]), encoding="utf-8")
            _json(
                bundle / "manifest.json",
                {
                    "schema_version": 1,
                    **evidence,
                    "config_sha256": sha256(args.config),
                    "frozen_manifest_sha256": sha256(frozen_path),
                    "code_files_sha256": code,
                    "code_sha256": fingerprint(code),
                    "artifacts_sha256": {p.name: sha256(p) for p in sorted(bundle.iterdir())},
                },
            )
            bundle.rename(args.output_dir)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for key, default in {
        "config": Path("config/experiment_001.toml"),
        "panel-dir": Path("data/research_inputs/exp_001"),
        "frozen-dir": EXPERIMENT / "results_v2",
        "output-dir": EXPERIMENT / "diagnostics_v1",
        "data-dir": Path("data/raw"),
        "archive-dir": Path("data/source/nse_cm_bhavcopy"),
        "status": Path("data/reference/nse_mii_security_status_observations.csv"),
        "actions": Path("data/reference/corporate_actions.csv"),
        "resolutions": Path("data/corporate_action_identity_audit/resolutions.csv"),
    }.items():
        parser.add_argument(f"--{key}", type=Path, default=default)
    args = parser.parse_args()
    try:
        run(args)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as exc:
        parser.exit(1, f"EXP-001 diagnostic aborted: {exc}\n")
    print(args.output_dir / "report.md")


if __name__ == "__main__":
    main()
