"""Validate EXP-001 inputs and publish one integrity-gated results bundle."""

import csv
import hashlib
import itertools
import json
import math
import platform
import subprocess
import tempfile
import tomllib
from dataclasses import asdict
from datetime import date
from pathlib import Path

import polars as pl

from indian_equity_ai.data_quality.research_integrity import run_research_integrity_gate
from indian_equity_ai.research.momentum_volume import (
    BENCHMARK,
    BOOKS,
    PROXY,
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
    schedule,
    trade,
    walk_forward,
)
from indian_equity_ai.research.successor_exits import load_successor_exits

ROOT = Path(__file__).resolve().parents[3]
REFERENCE_HASHES = {
    "status_observations": "status_input_sha256",
    "corporate_actions": "actions_input_sha256",
    "identity_resolutions": "resolutions_input_sha256",
}


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def fingerprint(hashes: dict[str, str]) -> str:
    return hashlib.sha256(
        "".join(f"{path}:{digest}\n" for path, digest in sorted(hashes.items())).encode()
    ).hexdigest()


def verify_panel(
    panel_dir: Path, data_dir: Path, protocol: Protocol, gate: dict
) -> tuple[list[date], dict[str, object]]:
    return verify_panel_inputs(panel_dir, data_dir, protocol.panel_start, protocol.panel_end, gate)


def verify_panel_inputs(
    panel_dir: Path, data_dir: Path, panel_start: date, panel_end: date, gate: dict
) -> tuple[list[date], dict[str, object]]:
    summary_path = panel_dir / "summary.json"
    summary = json.loads(summary_path.read_text())
    if (
        summary["schema_version"] != 1
        or summary["provider"] != "nse_cm_all_series"
        or summary["series"] != ["EQ"]
        or summary["start"] != panel_start.isoformat()
        or summary["end"] != panel_end.isoformat()
        or summary["missing_required_date_partitions"]
        or summary["missing_exact_mii_decision_dates"]
        or summary["missing_action_evidence_partition_dates"]
        or any(summary["conflict_counts"].values())
        or not summary["one_row_per_date_isin_series"]
        or not summary["adjustment_evidence"]["valid"]
    ):
        raise ExperimentError("EQ panel did not pass the experiment input preflight")
    if any(
        gate["input_hashes"].get(name) != summary[field] for name, field in REFERENCE_HASHES.items()
    ):
        raise ExperimentError("EQ panel references do not match the fresh integrity gate")
    panel_hash = sha256(panel_dir / "eq_research_panel.parquet")
    if panel_hash != summary["output_sha256"]:
        raise ExperimentError("EQ panel Parquet SHA-256 mismatch")
    universe_summary_hash = sha256(panel_dir / "point_in_time_universe" / "summary.json")
    if universe_summary_hash != summary["point_in_time_universe_sha256"]:
        raise ExperimentError("EQ panel universe summary SHA-256 mismatch")
    root = data_dir / "provider=nse_cm_all_series" / "interval=1d"
    market = {
        date.fromisoformat(path.stem.removeprefix("date=")): path.resolve()
        for path in root.glob("year=*/date=*.parquet")
    }
    decisions = sorted(day for day in market if panel_start <= day <= panel_end)
    next_session = min((day for day in market if day > panel_end), default=None)
    if (
        not decisions
        or next_session is None
        or [day.isoformat() for day in decisions] != summary["decision_dates"]
    ):
        raise ExperimentError("EQ panel decision dates do not match the current raw calendar")
    sources = {Path(record["path"]).resolve(): record for record in summary["source_partitions"]}
    required_dates = [date.fromisoformat(day) for day in summary["required_partition_dates"]]
    dates = [*decisions, next_session]
    if (
        set(dates) - set(required_dates)
        or set(required_dates) - market.keys()
        or {market[day] for day in required_dates} != sources.keys()
    ):
        raise ExperimentError("EQ panel source partition inventory mismatch")
    for path, record in sources.items():
        manifest = path.with_suffix(".manifest.json")
        if sha256(path) != record["sha256"] or sha256(manifest) != record["manifest_sha256"]:
            raise ExperimentError(f"EQ panel source or manifest SHA-256 mismatch: {path}")
    source_hash = hashlib.sha256(
        "".join(
            f"{row['path']}:{row['sha256']}:{row['manifest_sha256']}\n"
            for row in summary["source_partitions"]
        ).encode()
    ).hexdigest()
    if source_hash != summary["source_partitions_sha256"]:
        raise ExperimentError("EQ panel source fingerprint mismatch")
    return dates, {
        "panel_sha256": panel_hash,
        "panel_summary_sha256": sha256(summary_path),
        "universe_summary_sha256": universe_summary_hash,
        "source_partitions_sha256": source_hash,
        "reference_sha256": gate["input_hashes"],
        "panel_rows": summary["rows"],
        "panel_exclusions": summary["panel_exclusion_counts"],
        "corporate_action_counts": summary["action_counts"],
    }


def load_bars(path: Path, dates: list[date], expected_rows: int) -> dict[date, dict[Identity, Bar]]:
    columns = [
        "date",
        "decision_date",
        "status_observation_date",
        "membership_status",
        "status_evidence_complete",
        "isin",
        "exchange_instrument_id",
        "series",
        "adjusted_open",
        "adjusted_close",
        "volume",
        "turnover",
        "adjustment_factor",
    ]
    previous = dict(zip(dates[1:], dates[:-1], strict=True))
    bars = {day: {} for day in dates[1:]}
    frame = pl.read_parquet(path, columns=columns)
    if frame.height != expected_rows:
        raise ExperimentError("EQ panel row count mismatch")
    for (
        day,
        decision,
        status,
        member,
        complete,
        isin,
        instrument,
        series,
        *values,
    ) in frame.iter_rows():
        identity = (isin, instrument, series)
        if (
            day not in previous
            or previous[day] != decision
            or status != decision
            or member != "eligible"
            or not complete
            or not isin
            or not instrument
            or series != "EQ"
            or identity in bars[day]
        ):
            raise ExperimentError(f"Invalid market-bar identity or timestamp: {day} {identity}")
        opening, closing, volume, turnover, factor = values
        if not all(
            x is not None and math.isfinite(x) and x > 0 for x in (opening, closing, factor)
        ):
            raise ExperimentError(f"Invalid adjusted OHLC evidence: {day} {identity}")
        bars[day][identity] = Bar(opening, closing, volume or 0, turnover or 0.0, factor)
    if not all(bars.values()):
        raise ExperimentError("EQ panel has a session with no market bars")
    return bars


def load_members(
    panel_dir: Path, dates: list[date], decisions: list[int]
) -> tuple[dict[date, dict[Identity, str]], dict[str, str]]:
    membership = {}
    hashes = {}
    universe_dir = panel_dir / "point_in_time_universe"
    universe_summary = universe_dir / "summary.json"
    expected_hashes = json.loads(universe_summary.read_text())["output_sha256"]
    for i in decisions:
        day = dates[i]
        relative = (
            Path("point_in_time_universe") / f"year={day.year}" / (f"decision_date={day}.parquet")
        )
        path = panel_dir / relative
        hashes[relative.as_posix()] = sha256(path)
        if hashes[relative.as_posix()] != expected_hashes.get(
            path.relative_to(universe_dir).as_posix()
        ):
            raise ExperimentError(f"Decision membership SHA-256 mismatch: {relative}")
        frame = pl.read_parquet(
            path,
            columns=[
                "decision_date",
                "trade_date",
                "status_observation_date",
                "status_evidence_complete",
                "membership_status",
                "isin",
                "exchange_instrument_id",
                "series",
                "symbol_at_decision",
            ],
        )
        members = {}
        for (
            decision,
            entry,
            status,
            complete,
            state,
            isin,
            instrument,
            series,
            symbol,
        ) in frame.iter_rows():
            if decision != day or entry != dates[i + 1] or state == "conflict":
                raise ExperimentError(f"Invalid membership date or conflict in {relative}")
            if state != "eligible":
                continue
            identity = (isin, instrument, series)
            if (
                status != day
                or not complete
                or not isin
                or not instrument
                or series != "EQ"
                or not symbol
                or identity in members
            ):
                raise ExperimentError(f"Invalid eligible membership identity: {day} {identity}")
            members[identity] = symbol
        membership[day] = members
    return membership, hashes


def evaluate(
    periods: list[Period],
    bars: dict[date, dict[Identity, Bar]],
    protocol: Protocol,
    successors: dict[tuple[date, Identity], SuccessorExit] | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    if any(period.decision >= period.dates[0] for period in periods) or any(
        a.dates[-1] != b.dates[0] for a, b in itertools.pairwise(periods)
    ):
        raise ExperimentError("Overlapping or discontinuous forward return windows")
    opens = [periods[0].dates[0], *(day for period in periods for day in period.dates[1:])]
    daily_rows, orders, scenarios = [], [], {}
    for bps in protocol.sensitivity_bps:
        proxy = trade(opens, bars, [PROXY], 1, bps, require_entry=True)
        day_returns = {BENCHMARK: proxy.returns}
        totals = {
            BENCHMARK: {
                "turnover": proxy.turnover,
                "fees": proxy.fees,
                "trades": 2,
                "successor_exits": 0,
            }
        }
        period_returns = {
            BENCHMARK: [
                compounded(proxy.returns[i : i + protocol.holding_sessions])
                for i in range(0, len(proxy.returns), protocol.holding_sessions)
            ]
        }
        missed = {}
        for name in STRATEGIES:
            day_returns[name], period_returns[name] = [], []
            turnover = fees = trades = missed_count = successor_exits = 0
            for period in periods:
                picks = period.rankings[name][: protocol.positions]
                ledger = trade(
                    period.dates,
                    bars,
                    [row.identity for row in picks],
                    protocol.positions,
                    bps,
                    successors=successors,
                )
                day_returns[name].extend(ledger.returns)
                period_returns[name].append(compounded(ledger.returns))
                turnover += ledger.turnover
                fees += ledger.fees
                trades += 2 * sum(ledger.fills)
                missed_count += ledger.fills.count(False)
                successor_exits += (
                    sum(
                        (day, identity) in successors for identity, day in ledger.exit_dates.items()
                    )
                    if successors
                    else 0
                )
                if bps == protocol.cost_bps:
                    for index, (row, filled) in enumerate(zip(picks, ledger.fills, strict=True), 1):
                        exit_date = ledger.exit_dates.get(row.identity)
                        successor = (
                            successors.get((exit_date, row.identity))
                            if (successors and exit_date)
                            else None
                        )
                        orders.append(
                            {
                                "strategy": name,
                                "decision_date": period.decision,
                                "entry_open_date": period.dates[0],
                                "scheduled_exit_open_date": period.dates[-1],
                                "exit_open_date": exit_date,
                                "successor_status_date": successor.as_of if successor else None,
                                "successor_instrument_id": successor.identity[1]
                                if successor
                                else None,
                                "successor_series": successor.identity[2] if successor else None,
                                "successor_raw_open": successor.raw_open if successor else None,
                                "successor_source_row_sha256": (
                                    successor.source_row_sha256 if successor else None
                                ),
                                "rank": index,
                                "isin": row.identity[0],
                                "instrument_id": row.identity[1],
                                "series": row.identity[2],
                                "symbol": period.members[row.identity],
                                "momentum": row.momentum,
                                "relative_volume": row.relative_volume,
                                "score": row.score,
                                "filled": filled,
                                "candidates": len(period.rankings[name]),
                            }
                        )
            totals[name] = {
                "turnover": turnover,
                "fees": fees,
                "trades": trades,
                "successor_exits": successor_exits,
            }
            missed[name] = missed_count
        scenario = {}
        for name in BOOKS:
            scenario[name] = {
                **metrics(day_returns[name]),
                **totals[name],
                "unfilled_orders": missed.get(name, 0),
            }
            if name != BENCHMARK:
                scenario[name]["relative_to_proxy"] = (1 + compounded(day_returns[name])) / (
                    1 + compounded(proxy.returns)
                ) - 1
        scenarios[str(bps)] = scenario
        if bps != protocol.cost_bps:
            continue
        base_periods = period_returns
        nav = dict.fromkeys(BOOKS, 1.0)
        for i, day in enumerate(opens):
            row = {"date": day}
            for name in BOOKS:
                value = day_returns[name][i - 1] if i else 0.0
                nav[name] *= 1 + value
                row[f"{name}_return"] = value
                row[f"{name}_nav"] = nav[name]
            daily_rows.append(row)
    folds = []
    for i in range(0, len(periods), protocol.fold_periods):
        stop = min(i + protocol.fold_periods, len(periods))
        folds.append(
            {
                "decision_start": periods[i].decision,
                "entry_open": periods[i].dates[0],
                "exit_open": periods[stop - 1].dates[-1],
                "period_count": stop - i,
                **{name: compounded(base_periods[name][i:stop]) for name in BOOKS},
            }
        )
    return (
        {
            "first_decision": periods[0].decision,
            "first_open": opens[0],
            "last_open": opens[-1],
            "return_sessions": len(opens) - 1,
            "holding_periods": len(periods),
            "checks": {
                "feature_window_ends_at_decision_close": True,
                "membership_read_from_exact_decision_snapshot_not_entry_rows": True,
                "next_session_open_and_nonoverlapping_return_intervals": True,
                "adjustment_rebased_rankings_match": True,
                "all_filled_positions_have_complete_marks": True,
                "successor_exits_require_exact_pre_open_status_and_raw_identity": True,
            },
            "scenarios": scenarios,
            "folds": folds,
            "confidence": {
                f"{STRATEGIES[0]}_vs_{name}": confidence(
                    base_periods[STRATEGIES[0]], base_periods[name], protocol
                )
                for name in (STRATEGIES[1], BENCHMARK)
            },
        },
        daily_rows,
        orders,
    )


def _json(path: Path, content: dict) -> None:
    path.write_text(
        json.dumps(content, indent=2, sort_keys=True, default=str, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def _csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def report(
    result: dict, protocol: Protocol, gate: dict, provenance: dict, hashes: dict[str, str]
) -> str:
    def pct(value: float) -> str:
        return f"{value:.2%}"

    base = result["scenarios"][str(protocol.cost_bps)]
    lines = [
        "# EXP-001: Momentum + Volume",
        "",
        (
            f"Protocol v{protocol.protocol_version}. {result['holding_periods']} non-overlapping "
            f"holding periods ({result['return_sessions']} open-to-open returns), "
            f"{result['first_open']} to {result['last_open']}. First after-close decision: "
            f"{result['first_decision']}. No fitting or tuning dates; warm-up is feature history only."
        ),
        "",
        "## Results",
        "",
        f"Net metrics at {protocol.cost_bps} bps per buy or sell; annualized from 252 sessions.",
        "",
        (
            "| Book | Gross return | Net return | CAGR | Volatility | Sharpe | Max drawdown | "
            "Total turnover | Daily hit rate | Filled trades | Unfilled buys | EQ-to-BE exits |"
        ),
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in BOOKS:
        row = base[name]
        sharpe = f"{row['sharpe_zero_rf']:.2f}" if row["sharpe_zero_rf"] is not None else "n/a"
        lines.append(
            f"| {name} | {pct(result['scenarios']['0'][name]['total_return'])} | "
            f"{pct(row['total_return'])} | {pct(row['cagr'])} | "
            f"{pct(row['annualized_volatility'])} | {sharpe} | {pct(row['max_drawdown'])} | "
            f"{row['turnover']:.2f}x | {pct(row['daily_hit_rate'])} | {row['trades']} | "
            f"{row['unfilled_orders']} | {row['successor_exits']} |"
        )
    lines.extend(
        [
            "",
            "| Cost per side | Momentum + volume | Momentum only | NIFTYBEES proxy |",
            "|---:|---:|---:|---:|",
        ]
    )
    for cost, books in result["scenarios"].items():
        values = " | ".join(pct(books[name]["total_return"]) for name in BOOKS)
        lines.append(f"| {cost} bps | {values} |")
    lines.extend(
        [
            "",
            "### Chronological folds (net)",
            "",
            "| Entry open | Exit open | Periods | Momentum + volume | Momentum only | Proxy |",
            "|---|---|---:|---:|---:|---:|",
        ]
    )
    for fold in result["folds"]:
        values = " | ".join(pct(fold[name]) for name in BOOKS)
        lines.append(
            f"| {fold['entry_open']} | {fold['exit_open']} | {fold['period_count']} | {values} |"
        )
    lines.extend(
        [
            "",
            "### Confidence diagnostics",
            "",
            (
                f"Paired circular moving-block bootstrap, {protocol.bootstrap_samples:,} resamples, "
                f"{protocol.bootstrap_block_periods} holding periods per block. Intervals are descriptive, "
                "not evidence of statistical significance or future performance."
            ),
            "",
            (
                "| Combined strategy vs | Compounded net excess | Geometric excess per period | "
                "Relative hit rate | 95% bootstrap interval per period |"
            ),
            "|---|---:|---:|---:|---:|",
        ]
    )
    for name, pair in result["confidence"].items():
        interval = pair["ci_95"]
        bounds = f"[{pct(interval[0])}, {pct(interval[1])}]" if interval else "insufficient periods"
        lines.append(
            f"| {name.removeprefix('momentum_volume_vs_')} | "
            f"{pct(pair['compounded_relative_return'])} | "
            f"{pct(pair['geometric_relative_return_per_period'])} | "
            f"{pct(pair['relative_hit_rate'])} | {bounds} |"
        )
    lines.extend(
        [
            "",
            "## Limitations",
            "",
            "- NIFTYBEES is a traded Nifty 50 ETF proxy, not the official index or total-return index.",
            (
                "- This is a single historical sample, not an independent prospective holdout. "
                "Short samples, concentrated holdings, and regime dependence limit inference."
            ),
            (
                "- NSE EQ membership is not historical Nifty membership. The INE filter is an "
                "instrument heuristic. The calendar uses locally observed raw sessions."
            ),
            (
                "- Split/bonus adjustments are limited to resolved actions; dividends, unresolved actions "
                "and terminal delisting proceeds are not modeled. A missing mark without a verified "
                "successor blocks publication. Unfilled entries stay in cash without replacement."
            ),
            (
                "- Fractional shares and full open liquidity are assumed. Flat costs are a scenario, "
                "not historical fee schedules, auction queue/impact modeling or capacity estimates."
            ),
            "",
            "## Provenance",
            "",
            (
                f"- Fresh integrity gate: **{gate['verdict']}**; warnings: "
                f"{', '.join(gate['warning_checks']) or 'none'}."
            ),
            (
                f"- Code base commit: `{provenance['git_head']}`; dirty tracked worktree: "
                f"`{provenance['git_tracked_dirty']}`."
            ),
            f"- Source and test tree SHA-256: `{provenance['code_sha256']}`",
            f"- Config SHA-256: `{provenance['config_sha256']}`",
            f"- Panel Parquet SHA-256: `{provenance['panel_sha256']}`",
            f"- Panel summary SHA-256: `{provenance['panel_summary_sha256']}`",
            f"- Raw partition fingerprint: `{provenance['source_partitions_sha256']}`",
            f"- Used membership file fingerprint: `{provenance['membership_sha256']}`",
            f"- Integrity report SHA-256: `{hashes['integrity.json']}`",
            f"- Machine-readable results SHA-256: `{hashes['results.json']}`",
            "",
            (
                "The [manifest](manifest.json) pins reference inputs, code files, membership "
                "snapshots and every other bundle artifact."
            ),
            "",
        ]
    )
    return "\n".join(lines)


def run_experiment(
    config: Path,
    panel_dir: Path,
    output_dir: Path,
    *,
    data_dir: Path,
    archive_dir: Path,
    status_path: Path,
    actions_path: Path,
    resolutions_path: Path,
) -> dict:
    if output_dir.exists():
        raise FileExistsError(f"Experiment bundle already exists: {output_dir}")
    config_bytes = config.read_bytes()
    protocol = Protocol(**tomllib.loads(config_bytes.decode("utf-8")))
    with tempfile.TemporaryDirectory(prefix="exp-001-integrity-") as work:
        gate = run_research_integrity_gate(
            data_dir=data_dir,
            archive_dir=archive_dir,
            status_path=status_path,
            actions_path=actions_path,
            resolutions_path=resolutions_path,
            output_dir=Path(work),
        )
        if gate.get("verdict") not in {"PASS", "PASS_WITH_WARNINGS"} or not gate.get("passed"):
            failures = "; ".join(
                f"{row['name']}: {row['detail']}" for row in gate["checks"] if not row["passed"]
            )
            raise ExperimentError(f"Integrity gate failed: {failures or gate['verdict']}")
        dates, provenance = verify_panel(panel_dir, data_dir, protocol, gate)
        bars = load_bars(panel_dir / "eq_research_panel.parquet", dates, provenance["panel_rows"])
        dates = dates[1:]  # The first decision has no same-day bar in the supplied panel.
        members, membership_hashes = load_members(panel_dir, dates, schedule(dates, protocol))
        periods = walk_forward(dates, bars, members, protocol)
        successors = load_successor_exits(
            periods, bars, protocol, data_dir, status_path, actions_path
        )
        result, daily, orders = evaluate(periods, bars, protocol, successors)
        code = {
            path.relative_to(ROOT).as_posix(): sha256(path)
            for path in sorted([*ROOT.glob("src/**/*.py"), *ROOT.glob("tests/**/*.py")])
        }
        provenance.update(
            {
                "git_head": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
                ).strip(),
                "git_tracked_dirty": bool(
                    subprocess.check_output(
                        ["git", "status", "--porcelain", "--untracked-files=no"],
                        cwd=ROOT,
                    )
                ),
                "code_files_sha256": code,
                "code_sha256": fingerprint(code),
                "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
                "membership_files_sha256": membership_hashes,
                "membership_sha256": fingerprint(membership_hashes),
                "python": platform.python_version(),
                "polars": pl.__version__,
            }
        )
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".exp-001-", dir=output_dir.parent) as stage:
            bundle = Path(stage) / "bundle"
            bundle.mkdir()
            (bundle / "integrity.json").write_bytes((Path(work) / "summary.json").read_bytes())
            _json(bundle / "results.json", {"protocol": asdict(protocol), **result})
            _csv(bundle / "daily.csv", daily)
            _csv(bundle / "orders.csv", orders)
            hashes = {path.name: sha256(path) for path in sorted(bundle.iterdir())}
            (bundle / "report.md").write_text(
                report(result, protocol, gate, provenance, hashes), encoding="utf-8"
            )
            hashes["report.md"] = sha256(bundle / "report.md")
            _json(
                bundle / "manifest.json",
                {"schema_version": 1, **provenance, "artifacts_sha256": hashes},
            )
            bundle.rename(output_dir)
    return result
