# EXP-002-H follow-up: broad-market benchmark

Same 16 blocks and opens as the [frozen study](../historical_v1/report.md): 2024-08-08 to 2025-11-21. Integrity gate: **PASS**.

[MONIFTY500](https://www.motilaloswalmf.com/mutual-funds/motilal-oswal-nifty-500-etf) tracks the Nifty 500 TRI. We use traded ETF opens, not the index series or total returns. Both ETFs are held over the same period with one buy and one sell; fees match each scenario.

| Scenario | 20-session | 5-session | MONIFTY500 | NIFTYBEES | 20-session minus broad |
|---|---:|---:|---:|---:|---:|
| 0 bps, zero recovery | -10.56% | -10.28% | 5.43% | 9.29% | -15.99 pp |
| 25 bps, last-open recovery | -9.15% | -28.03% | 4.91% | 8.74% | -14.06 pp |
| 25 bps, zero recovery | -17.43% | -34.85% | 4.91% | 8.74% | -22.34 pp |

## What the benchmark explains

- Before modeled costs, the broad ETF minus NIFTYBEES gap was **-3.85 pp**. The 20-session book minus the broad ETF gap was **-15.99 pp**. These two differences add up to the original gross gap versus NIFTYBEES.
- Changing the mark treatment from zero to last-open recovery lifted 25 bps returns by **+8.28 pp** for 20 sessions and **+6.82 pp** for five sessions. These are scenarios, not realized recoveries or bounds.

Nifty 500 weights and constituents differ from the study’s liquidity-filtered equal-weight universe. The differences above are a benchmark comparison, not a causal decomposition of universe selection, weighting, or fund tracking error. See the [provenance manifest](manifest.json) and [paired blocks](blocks.csv).
