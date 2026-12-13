# EXP-002-H: Historical rebalance cadence

**Exploratory, not the prospective holdout.** 16 paired blocks, 2024-08-08 to 2025-11-21. Integrity gate: **PASS**.

| Scenario | 20-session | 5-session | NIFTYBEES | 20 vs 5 relative return | Paired 95% interval per block |
|---|---:|---:|---:|---:|---:|
| 25 bps, zero recovery | -17.43% | -34.85% | 8.74% | 26.73% | [1.41%, 1.56%] |
| 25 bps, last-open recovery | -9.15% | -28.03% | 8.74% | 26.24% | [1.38%, 1.54%] |
| 0 bps, zero recovery | -10.56% | -10.28% | 9.29% | -0.31% | [-0.10%, 0.05%] |

Action evidence: 101 exact EQ events accepted by the panel. Share capital changes not modeled at the affected open are handled as mark exceptions, not assumed to be price losses.

| Book | Candidate slots | Cash entries | Unverified held marks | Verified BE exits |
|---|---:|---:|---:|---:|
| equal_weight_20 | 12,940 | 2 | 77 | 86 |
| equal_weight_5 | 51,521 | 8 | 81 | 102 |

Identical dates, universe rules and cost assumptions. The zero/last-open scenarios are hypothetical mark recoveries, not executable exits or bounds. Because the books hold for different lengths, unresolved marks can affect them differently.

Local observed calendar, ex-date actions only, no dividends or market-impact model, and one historical sample. No prospective dates or EXP-001 results were used in this comparison. See the [predeclared protocol](../historical_protocol.md) and [provenance manifest](manifest.json).
