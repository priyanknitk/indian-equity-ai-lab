# EXP-002 — Equal-weight rebalance cadence

**Protocol v1, prospective. No interim or holdout result.** This implements
the [EXP-001 follow-up proposal](../exp_001_momentum_volume/README.md). Does
rebalancing every 20 NSE sessions instead of every five improve the same
equal-weight portfolio, net of costs?

The separate [EXP-002-H historical report](historical_v1/report.md) compares both
cadences on pre-EXP-001 dates. It is exploratory and does not change this protocol
or count toward its prospective holdout. The [broad-market follow-up](historical_benchmark_v1/report.md)
compares the same books and dates with the MONIFTY500 ETF. Reproduce that follow-up
from the frozen historical artifacts with
`uv run python -m indian_equity_ai.research.historical_cadence_benchmark`.
The [liquidity and weighting follow-up](historical_universe_v1/report.md) crosses
the original and higher turnover floors with equal and liquidity-based weights.
Reproduce with `uv run python -m indian_equity_ai.research.historical_universe`.

**Historical closeout:** Do not promote any tested portfolio over the Nifty 500
ETF benchmark. Slower rebalancing reduced trading costs, but the gross shortfall
and sensitivity to unresolved marks remained. The liquidity filter improved net
returns by less than one percentage point, and liquidity weighting was not
consistently helpful. No further tuning is planned on this historical window.
This decision does not change the prospective protocol below.

## Fixed schedule and portfolio rules

- Anchor on the first NSE CM session **strictly after 2026-12-14**: decide
  after its close and enter at the next actual session's open. Do not roll
  the anchor or skip a later decision if evidence or eligible names are
  missing. The first 24 consecutive 20-session open-to-open blocks are the
  entire holdout, requiring 481 opens including terminal liquidation. Four
  adjacent five-session periods nest within every 20-session block, sharing
  its first and last opens. At a shared boundary, liquidate the old book and
  enter the new one at that same open using the preceding close for selection.
- At each decision use exact-date point-in-time MII-eligible EQ identities;
  include every `INE` identity with observed EQ bars and positive volume and
  turnover on the decision session and all 20 preceding sessions. Average
  turnover across those preceding 20 sessions (excluding the decision session)
  must be at least INR 100 million. No scoring, ranking, cap, or substitutions.
- Allocate one equal budget slot per candidate, sized on adjusted opens; the
  buy fee fits inside the slot. A candidate without an eligible entry bar
  stays in cash at zero yield without redistributing its slot. No intra-period
  reweighting or replacement. Sell all held slots at the final open except
  verified early exits. Charge 25 bps of notional on each buy and sell, including
  sell-and-buy of continuing names at a scheduled boundary; no netting.
- Both books mark held EQ positions at each intervening adjusted open. On a
  first missing held EQ open, use the existing sell-only verified EQ→BE rule:
  exact prior-session MII confirms the old EQ is ineligible and the unique
  eligible successor has the same ISIN and symbol with a recorded BE
  instrument ID; the all-series successor open is unique, positive, has
  traded volume and a source-row fingerprint, and no split/bonus coincides
  with the exit. Apply the last EQ adjustment factor; hold proceeds in cash.
  If that verification fails, abort the whole holdout. Do not forward-fill or
  write down to zero: unknown proceeds are not cash, and differential mark
  failures could otherwise confound the cadence comparison. A failure is
  **no estimable result under this protocol**, not a loss or permission to
  drop a block or change the rules.
- Hold the exact NIFTYBEES EQ identity (`INF204KB14I2`, `10576`) from the
  same first open to the same terminal open with one buy and one sell, each
  at 25 bps. All proxy opens are required. These are modeled, split/bonus
  adjusted **price** returns, not dividend-inclusive total returns or a live
  execution claim; no capacity, market impact, or cash interest is modeled.

## Comparison and decision

Compound the four short-period net returns in each long block. Report each
book's compounded net return over 24 blocks; net excess versus NIFTYBEES is
the difference in cumulative returns. The paired cadence estimand is
`exp(mean(log1p(R20) - log1p(R5 compounded within block))) - 1`, a geometric
relative return per 20-session block. The percentile 95% interval uses 5,000
paired circular moving-block bootstrap resamples of the 24 ordered pairs,
with length three and seed `2002`. Success requires **both** strictly positive
20-session compounded net excess versus NIFTYBEES and a strictly positive
lower interval endpoint. This tests this one grid and window with only 24
comparison units; it does not establish optimal cadence or generalizability.

## Reproduce after the holdout

Supply a complete, independently verified **actual NSE CM session** calendar
(ISO dates, one per line or CSV with `date` column), covering at least the 21
sessions before the anchor through terminal liquidation. Do not derive it from
the local trading files or a weekday guess. If the anchor has calendar index
`a`, build the existing EQ panel with `--start` at `a-21`, `--end` at `a+480`,
and include the raw partition at `a+481`. Those are indices, not calendar days.
Use `--expected-sessions` for both commands:

```bash
uv run ieal build-research-inputs-eq-panel \
  --start "$PANEL_START" --end "$PANEL_END" --expected-sessions "$NSE_SESSIONS" \
  --output-dir data/research_inputs/exp_002
uv run ieal run-exp-002 --expected-sessions "$NSE_SESSIONS"
```

Use the canonical local inputs from the [integrity gate docs](../../docs/research-integrity-gate.md);
see `--help` for path overrides. The runner refuses incomplete coverage, won't
run until after the terminal session (India time), verifies against a fresh
gate and the panel/reference/source/membership hashes, and publishes only a
complete bundle to a new directory. The bundle contains the ordered blocks,
periods, order/exit evidence, results, integrity report, human report, and
hash manifest. The local 2026 data is **not** a holdout; never substitute it.
