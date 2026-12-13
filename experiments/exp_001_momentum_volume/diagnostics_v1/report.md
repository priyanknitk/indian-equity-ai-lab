# EXP-001 diagnostics: universe, concentration, and rank quality

Exploratory replay of all 42 original holding periods. The original strategy and results were not changed. This is not a new holdout.

| Portfolio | Gross | Net |
|---|---:|---:|
| momentum_only | -10.24% | -27.24% |
| momentum_volume | -20.11% | -35.24% |
| niftybees_proxy | -0.32% | -0.81% |
| Same-universe equal weight | 5.61% | -14.40% |

Every decision-eligible name with complete features received the same budget. The clock, fees, and verified successor exits match EXP-001. The main comparison writes unverified positions down to zero on the first missing open; the last-mark stress instead freezes the prior open and returns -12.15% net. Neither imputes a trade or establishes a bound on achievable returns.

Momentum-only compounded net excess versus equal weight: **-15.00%**.

## Did higher momentum ranks predict better returns?

Across 42 decisions with a defined Spearman rank correlation, the mean was **-0.011**, median **-0.007**, and **50.00%** were positive.

| Momentum quintile | Mean gross holding-period return |
|---|---:|
| Q1 | 0.24% |
| Q2 | 0.19% |
| Q3 | 0.17% |
| Q4 | 0.18% |
| Q5 | 0.32% |

Q1 is lowest momentum; Q5 is highest. Rank diagnostics use observed outcomes only, including verified early-exit proceeds held as cash. Groups are sized within each decision and averaged across decisions. Outcomes are not independent across names.

Coverage: **38,199 / 38,223** candidate-periods observed; 0 unfilled entries, 24 unverified exits, and 55 verified successor exits. Omitting unresolved outcomes can bias the rank diagnostics.

Fresh integrity gate: **PASS**. See [manifest](manifest.json) for input and artifact hashes, [periods](periods.csv) for timing and cross-sectional diagnostics, and [unverified exits](unverified_exits.json) for mark exceptions.
