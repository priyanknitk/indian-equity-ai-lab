# Methodology

## Universe and signal

Use historical, exact-date NSE CM MII `eligible` rows in the EQ series, matched to the EQ
panel by `(ISIN, exchange instrument ID, series)`. Restrict strategy candidates to the `INE`
ISIN prefix (a heuristic for domestic corporate securities, not index membership).
Require uninterrupted positive-volume, positive-turnover bars through the decision session,
and average raw traded value of at least INR 100 million over the previous 20 sessions.

- Momentum: adjusted decision close divided by the adjusted close 20 sessions earlier, less one.
- Relative volume: decision volume divided by mean volume over the previous 20 sessions.
  Divide each raw volume by its split/bonus adjustment factor first to compare like units.
- Dense-rank each feature over distinct values from zero to one. Sort momentum-only by
  momentum rank and momentum + volume by `0.75 × momentum rank + 0.25 × volume rank`.
  Round features and scores to 12 decimal places for ranking; break final ties by identity.

The panel's `date` is the bar date, not its membership decision date. A feature may use only
bars dated through today's close, and orders use today's separate MII membership snapshot.
Rankings are replayed after rebasing each name's factors to its decision date: later common
split/bonus scaling must not change ranks. No changes in ISIN or instrument ID are bridged.

## Walk-forward and execution

The baseline uses the December 18, 2025–December 10, 2026 panel decision range (chosen to stay
within the local actions export) and begins evaluation with the first session on or after
February 2, 2026. The preceding sessions are feature warm-up only. There is no fitting,
tuning, random split, or overlapping return label; folds summarize consecutive groups of
eight holding periods, with the last fold allowed to be shorter.

At each after-close decision, choose up to 10 names. Each gets one tenth of starting capital
including purchase costs. Buy at the next session's adjusted open, let positions drift
without rebalancing, and sell five open-to-open intervals later. Sell and buy separately
even if the same name is selected in consecutive periods; this conservatively charges both
legs. A missing entry leaves that slot in cash with no substitute. Discard only the terminal
interval that cannot complete before the panel ends. Assume fractional shares, no interest on
cash, and 25 bps on each side of
traded notional; show 0 and 50 bps sensitivities. Daily NAV uses adjusted opens; at shared
exit/re-entry opens it records post-exit, pre-entry capital, with the entry fee booked in
the following interval. Turnover is summed buy/sell notional divided by starting NAV per
holding period; a fill count includes both sides.

**Protocol amendment:** v1 stopped without calculating or publishing performance when a held
security moved out of EQ and no EQ open was available. V2 keeps the dates, signals, ranks,
sizing and costs unchanged. It permits a sell-only exit on the first missing held EQ open
if the previous session's exact MII snapshot marks the held EQ identity ineligible and
identifies one eligible BE successor with the same ISIN and symbol and a specific instrument
ID. The verified raw BE bar must match that identity and supply a positive-volume open.
Convert the BE open using the last EQ adjustment factor; a coincident split/bonus blocks the
exit. Proceeds remain cash until normal rebalancing. There is no successor entry, feature
bridging, or substitution. Missing or ambiguous exit evidence still fails the run.

The market benchmark buys and holds **NIFTYBEES** over the same first and last opens,
including one entry and one exit cost. It is an investable ETF proxy, not the official index.
Momentum-only uses the same rules, universe, dates and costs as the combined strategy.

## Confidence and provenance

Compare paired, non-overlapping five-session log NAV changes against each comparator. Report
compounded relative return, geometric per-period excess, the fraction of periods with
positive excess, and a deterministic 95% percentile interval from 5,000 circular moving-block
resamples of four consecutive holding periods. Suppress intervals below 12 periods. These
are descriptive intervals under serial-dependence assumptions, not tests of future efficacy.

The runner invokes the integrity gate before publishing anything, requires its reference
hashes to match the panel summary, verifies panel and raw partition hashes, and rejects
timing or identity violations. The published manifest binds the code, configuration, input
evidence, and results. The local calendar is not an independent exchange-calendar guarantee;
the panel only adjusts resolved split/bonus events and does not model dividends, terminal
delisting proceeds, auction queueing, capacity, or market impact.

Do not modify the final test protocol after inspecting final test performance. If the protocol changes, create a new experiment version and disclose the change.
