# EXP-001 — Momentum + Volume

**Protocol v2:** fixed-rule, long-only NSE EQ walk-forward baseline with verified EQ-to-BE exits.

Does adding unusual volume to trailing momentum improve five-session portfolio returns, net of trading costs?

The [published v2 report](results_v2/report.md) covers 42 holding periods. At 25 bps
per side, momentum + volume returned **−35.24%**, versus **−27.24%** for momentum-only
and **−0.81%** for the NIFTYBEES proxy. The paired 95% bootstrap interval for the
incremental volume signal crossed zero; this sample does not support an improvement.

See the [methodology](methodology.md) and [versioned configuration](../../config/experiment_001.toml).

Reproduce from the repository root with the local canonical inputs described in the
[integrity gate docs](../../docs/research-integrity-gate.md):

```bash
uv sync --extra dev
uv run ieal build-research-inputs-eq-panel \
  --start 2025-12-18 --end 2026-12-10 \
  --output-dir data/research_inputs/exp_001
uv run ieal run-exp-001 --output-dir data/experiments/exp_001_replay
```

Skip the panel-build command if that exact validated panel is already available. The runner
requires a new output directory; it never overwrites a previous result. Every bundle contains
`report.md`, `results.json`, `daily.csv`, `orders.csv`, `integrity.json`, and `manifest.json`.

To replay the exploratory [same-universe and rank diagnostics](diagnostics_v1/report.md)
without changing the original run:

```bash
uv run python -m indian_equity_ai.research.diagnose_exp_001 \
  --output-dir data/experiments/exp_001_diagnostics_replay
```

**Proposed EXP-002 holdout:** Test one change to the same-universe equal-weight
comparator: rebalance and hold for 20 sessions instead of five. Keep the
universe, sizing, execution and 25 bps per-side costs fixed. Compare both on
identical opens, aggregating four five-session returns into each 20-session
comparison block. Start with the first eligible session after December 14,
2026 and evaluate the first 24 complete blocks without intermediate tuning.
Count a win only if net compounded excess is positive versus NIFTYBEES and
the paired 95% bootstrap interval versus five-session equal weight lies
entirely above zero (5,000 circular resamples of three consecutive blocks).
Predefine and apply the same mark policy to both books before opening the
holdout. This is a proposed protocol, not a result.

See the [EXP-002 prospective runner and locked protocol](../exp_002_rebalance_cadence/README.md).
