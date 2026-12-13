"""Compare the frozen EXP-002-H books with a broad-market ETF on identical opens."""

import csv
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from indian_equity_ai.data_quality.research_integrity import run_research_integrity_gate
from indian_equity_ai.research.experiment_001 import (
    ROOT,
    _csv,
    _json,
    fingerprint,
    load_bars,
    sha256,
    verify_panel_inputs,
)
from indian_equity_ai.research.experiment_002 import (
    BENCHMARK,
    COST_BPS,
    LONG,
    LONG_BOOK,
    SHORT_BOOK,
    Holdout,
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
from indian_equity_ai.research.historical_cadence_inputs import INPUT_DIR
from indian_equity_ai.research.momentum_volume import PROXY, ExperimentError, compounded, trade

OUTPUT = FROZEN.parent / "historical_benchmark_v1"
BROAD = ("INF247L01BU1", "19237", "EQ")
BROAD_NAME = "monifty500_proxy"
SOURCE = "https://www.motilaloswalmf.com/mutual-funds/motilal-oswal-nifty-500-etf"
COSTS = {
    "25 bps, zero recovery": COST_BPS,
    "25 bps, last-open recovery": COST_BPS,
    "0 bps, zero recovery": 0,
}


def compare(frozen: dict, broad_returns: dict[int, float]) -> dict:
    scenarios = {}
    for name, row in frozen["scenarios"].items():
        broad = broad_returns[COSTS[name]]
        books = row["compounded_net_returns"]
        scenarios[name] = {
            **books,
            BROAD_NAME: broad,
            "broad_minus_large_cap": broad - books[BENCHMARK],
            "20_session_minus_broad": books[LONG_BOOK] - broad,
            "5_session_minus_broad": books[SHORT_BOOK] - broad,
        }
    zero, marked = (
        scenarios[f"25 bps, {treatment} recovery"] for treatment in ("zero", "last-open")
    )
    return {
        "scenarios": scenarios,
        "mark_sensitivity": {book: marked[book] - zero[book] for book in (LONG_BOOK, SHORT_BOOK)},
    }


def render(result: dict) -> str:
    def pp(value: float) -> str:
        return f"{value * 100:+.2f} pp"

    rows = [
        "# EXP-002-H follow-up: broad-market benchmark",
        "",
        (
            f"Same {result['blocks']} blocks and opens as the [frozen study](../historical_v1/report.md): "
            f"{result['entry_open']} to {result['exit_open']}. Integrity gate: **{result['gate']}**."
        ),
        "",
        (
            f"[MONIFTY500]({SOURCE}) tracks the Nifty 500 TRI. We use traded ETF opens, not the "
            "index series or total returns. Both ETFs are held over the same period with one "
            "buy and one sell; fees match each scenario."
        ),
        "",
        "| Scenario | 20-session | 5-session | MONIFTY500 | NIFTYBEES | 20-session minus broad |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, row in result["scenarios"].items():
        returns = " | ".join(
            f"{row[key]:.2%}" for key in (LONG_BOOK, SHORT_BOOK, BROAD_NAME, BENCHMARK)
        )
        rows.append(f"| {name} | {returns} | {pp(row['20_session_minus_broad'])} |")
    gross = result["scenarios"]["0 bps, zero recovery"]
    marks = result["mark_sensitivity"]
    rows.extend(
        [
            "",
            "## What the benchmark explains",
            "",
            (
                f"- Before modeled costs, the broad ETF minus NIFTYBEES gap was "
                f"**{pp(gross['broad_minus_large_cap'])}**. The 20-session book minus the broad ETF "
                f"gap was **{pp(gross['20_session_minus_broad'])}**. These two differences add up "
                "to the original gross gap versus NIFTYBEES."
            ),
            (
                f"- Changing the mark treatment from zero to last-open recovery lifted 25 bps returns "
                f"by **{pp(marks[LONG_BOOK])}** for 20 sessions and **{pp(marks[SHORT_BOOK])}** for "
                "five sessions. These are scenarios, not realized recoveries or bounds."
            ),
            "",
            (
                "Nifty 500 weights and constituents differ from the study’s liquidity-filtered "
                "equal-weight universe. The differences above are a benchmark comparison, not a "
                "causal decomposition of universe selection, weighting, or fund tracking error. "
                "See the [provenance manifest](manifest.json) and [paired blocks](blocks.csv)."
            ),
            "",
        ]
    )
    return "\n".join(rows)


def run() -> None:
    if OUTPUT.exists():
        raise FileExistsError(OUTPUT)
    manifest_path = FROZEN / "manifest.json"
    frozen = json.loads(manifest_path.read_text())
    if any(sha256(FROZEN / file) != digest for file, digest in frozen["artifacts_sha256"].items()):
        raise ExperimentError("Frozen historical artifact hash mismatch")
    prior = json.loads((FROZEN / "results.json").read_text())
    with (FROZEN / "blocks.csv").open(newline="") as handle:
        block_rows = list(csv.DictReader(handle))
    with TemporaryDirectory(prefix="exp-002-h-benchmark-gate-") as scratch:
        work = Path(scratch)
        gate = run_research_integrity_gate(
            actions_path=INPUT_DIR / "corporate_actions.csv",
            resolutions_path=INPUT_DIR / "resolutions.csv",
            output_dir=work,
        )
        if not gate["passed"]:
            raise ExperimentError(f"Benchmark integrity gate failed: {gate['failed_checks']}")
        dates, evidence = verify_panel_inputs(PANEL_DIR, Path("data/raw"), START, END, gate)
        for key in (
            "panel_sha256",
            "panel_summary_sha256",
            "reference_sha256",
            "source_partitions_sha256",
        ):
            if evidence[key] != frozen[key]:
                raise ExperimentError(f"Benchmark input does not match frozen study: {key}")
        opens = Holdout(dates).opens
        if len(opens) != BLOCKS * LONG + 1:
            raise ExperimentError("Unexpected historical benchmark window")
        bars = load_bars(PANEL_DIR / "eq_research_panel.parquet", dates, evidence["panel_rows"])
        broad_totals = {}
        output_rows = []
        for name, bps in COSTS.items():
            match = [row for row in block_rows if row["scenario"] == name]
            interval_dates = [
                (str(opens[i]), str(opens[i + LONG])) for i in range(0, len(opens) - 1, LONG)
            ]
            if [(row["entry_open"], row["exit_open"]) for row in match] != interval_dates:
                raise ExperimentError("Benchmark blocks do not match the frozen study")
            broad = trade(opens, bars, [BROAD], 1, bps, require_entry=True)
            large = trade(opens, bars, [PROXY], 1, bps, require_entry=True)
            broad_totals[bps] = compounded(broad.returns)
            for i, row in enumerate(match):
                window = slice(i * LONG, (i + 1) * LONG)
                if not math.isclose(
                    compounded(large.returns[window]),
                    float(row[BENCHMARK]),
                    rel_tol=0,
                    abs_tol=1e-12,
                ):
                    raise ExperimentError("NIFTYBEES replay differs from frozen study")
                output_rows.append({**row, BROAD_NAME: compounded(broad.returns[window])})
        result = {
            **compare(prior, broad_totals),
            "blocks": BLOCKS,
            "entry_open": opens[0],
            "exit_open": opens[-1],
            "gate": gate["verdict"],
        }
        code = {
            path.relative_to(ROOT).as_posix(): sha256(path)
            for path in sorted([*ROOT.glob("src/**/*.py"), *ROOT.glob("tests/**/*.py")])
        }
        with TemporaryDirectory(dir=OUTPUT.parent) as stage:
            bundle = Path(stage) / "bundle"
            bundle.mkdir()
            (bundle / "integrity.json").write_bytes((work / "summary.json").read_bytes())
            _json(bundle / "results.json", result)
            _csv(bundle / "blocks.csv", output_rows)
            (bundle / "report.md").write_text(render(result), encoding="utf-8")
            _json(
                bundle / "manifest.json",
                {
                    **evidence,
                    "frozen_manifest_sha256": sha256(manifest_path),
                    "benchmark_identity": BROAD,
                    "benchmark_source": SOURCE,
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
