# EXP-002-H follow-up: liquidity filter and weighting

Same 16 historical blocks and 20-session cadence. Integrity gate: **PASS**.

Cross the original INR 100m prior-20-session average daily turnover floor with an INR 1bn floor and use either equal weights or weights proportional to the square root of the same trailing turnover. Turnover is not capitalization. The filter and weighting are fixed for the whole run; no settings were swept.

| Scenario | Original equal | Original weighted | High-liquidity equal | High-liquidity weighted | MONIFTY500 |
|---|---:|---:|---:|---:|---:|
| 25 bps, zero recovery | -17.43% | -17.43% | -16.69% | -17.31% | 4.91% |
| 25 bps, last-open recovery | -9.15% | -8.49% | -8.20% | -7.46% | 4.91% |
| 0 bps, zero recovery | -10.56% | -10.55% | -9.76% | -10.43% | 5.43% |

### Change versus the matched baseline (percentage points)

| Scenario | Filter at equal weight | Weight within original universe | Weight within high-liquidity subset |
|---|---:|---:|---:|
| 25 bps, zero recovery | +0.74 | +0.01 | -0.62 |
| 25 bps, last-open recovery | +0.95 | +0.66 | +0.75 |
| 0 bps, zero recovery | +0.80 | +0.01 | -0.67 |

### Concentration and unresolved marks

| Book | Mean holdings | Mean effective holdings | Mean starting weight with unverified mark |
|---|---:|---:|---:|
| base_equal | 809 | 809 | 0.58% |
| base_liquidity_weighted | 809 | 534 | 0.63% |
| liquid_equal | 242 | 242 | 0.59% |
| liquid_weighted | 242 | 208 | 0.69% |

Effective holdings are `1 / sum(weight^2)`. Unverified weight is measured at the start of each block, not as a realized loss. Missing entries stay in cash; the zero and last-open recoveries are scenarios, not fills or bounds.

This is an in-sample follow-up, not evidence of predictive alpha or a causal decomposition of the benchmark gap. No dividends or market-impact model. See [blocks](blocks.csv) and the [provenance manifest](manifest.json).
