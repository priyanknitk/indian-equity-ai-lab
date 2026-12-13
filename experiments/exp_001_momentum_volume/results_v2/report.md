# EXP-001: Momentum + Volume

Protocol v2. 42 non-overlapping holding periods (210 open-to-open returns), 2026-02-03 to 2026-12-10. First after-close decision: 2026-02-02. No fitting or tuning dates; warm-up is feature history only.

## Results

Net metrics at 25 bps per buy or sell; annualized from 252 sessions.

| Book | Gross return | Net return | CAGR | Volatility | Sharpe | Max drawdown | Total turnover | Daily hit rate | Filled trades | Unfilled buys | EQ-to-BE exits |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| momentum_volume | -20.11% | -35.24% | -40.63% | 29.92% | -1.59 | -36.70% | 83.58x | 46.67% | 840 | 0 | 10 |
| momentum_only | -10.24% | -27.24% | -31.72% | 32.90% | -0.99 | -34.65% | 83.72x | 45.71% | 840 | 0 | 16 |
| niftybees_proxy | -0.32% | -0.81% | -0.97% | 16.50% | 0.02 | -13.53% | 1.99x | 51.90% | 2 | 0 | 0 |

| Cost per side | Momentum + volume | Momentum only | NIFTYBEES proxy |
|---:|---:|---:|---:|
| 0 bps | -20.11% | -10.24% | -0.32% |
| 25 bps | -35.24% | -27.24% | -0.81% |
| 50 bps | -47.51% | -41.02% | -1.31% |

### Chronological folds (net)

| Entry open | Exit open | Periods | Momentum + volume | Momentum only | Proxy |
|---|---|---:|---:|---:|---:|
| 2026-02-03 | 2026-04-06 | 8 | -16.56% | -13.96% | -13.00% |
| 2026-04-06 | 2026-06-04 | 8 | 9.60% | 13.49% | 3.89% |
| 2026-06-04 | 2026-07-31 | 8 | -7.18% | -4.59% | 3.52% |
| 2026-07-31 | 2026-09-28 | 8 | -2.77% | 3.72% | -3.40% |
| 2026-09-28 | 2026-11-26 | 8 | -21.76% | -25.27% | 10.16% |
| 2026-11-26 | 2026-12-10 | 2 | 0.27% | 0.76% | -0.38% |

### Confidence diagnostics

Paired circular moving-block bootstrap, 5,000 resamples, 4 holding periods per block. Intervals are descriptive, not evidence of statistical significance or future performance.

| Combined strategy vs | Compounded net excess | Geometric excess per period | Relative hit rate | 95% bootstrap interval per period |
|---|---:|---:|---:|---:|
| momentum_only | -11.00% | -0.28% | 47.62% | [-1.01%, 0.48%] |
| niftybees_proxy | -34.71% | -1.01% | 38.10% | [-2.15%, -0.05%] |

## Limitations

- NIFTYBEES is a traded Nifty 50 ETF proxy, not the official index or total-return index.
- This is a single historical sample, not an independent prospective holdout. Short samples, concentrated holdings, and regime dependence limit inference.
- NSE EQ membership is not historical Nifty membership. The INE filter is an instrument heuristic. The calendar uses locally observed raw sessions.
- Split/bonus adjustments are limited to resolved actions; dividends, unresolved actions and terminal delisting proceeds are not modeled. A missing mark without a verified successor blocks publication. Unfilled entries stay in cash without replacement.
- Fractional shares and full open liquidity are assumed. Flat costs are a scenario, not historical fee schedules, auction queue/impact modeling or capacity estimates.

## Provenance

- Fresh integrity gate: **PASS**; warnings: none.
- Code base commit: `8a4e2cbbbc1f35a24bbdd9f0404087bdac08c6c7`; dirty tracked worktree: `True`.
- Source and test tree SHA-256: `88123acabb6e096838853d629e8d3cf0ea90ec80334a19481ddc614637f0786d`
- Config SHA-256: `4ebbc7cb174a6b6b923bd09f3d362cf2af49896873b19f748e7bacac4b9d6863`
- Panel Parquet SHA-256: `1e1ed65f67e60849031a135fbb0b787d4455de1057f6177b2c1b561b1ef604ca`
- Panel summary SHA-256: `a4b4220a79f8146c78893cf52baef241f40b3a9e0f6d3f8fde5f8be15a7ed776`
- Raw partition fingerprint: `e0092b376dfe6c3c4797daf7ac9a952ce47749c342fd414ace7b10b98bbcc159`
- Used membership file fingerprint: `90f12fd8f5ff5681850ea8fd9f75cbc540cf2279d43ffd0ed384c3cb0c4be2d5`
- Integrity report SHA-256: `8c2e8a296a7107e79908c8600dd3fa16ed14e70c4560f61c2a2bf1289e2edf02`
- Machine-readable results SHA-256: `e31130aeb2739a089ba0cd66877860c71c381979be4ec6ecf06fac7f6f0eeda3`

The [manifest](manifest.json) pins reference inputs, code files, membership snapshots and every other bundle artifact.
