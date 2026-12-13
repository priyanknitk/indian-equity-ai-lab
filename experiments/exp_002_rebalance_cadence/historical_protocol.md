# EXP-002-H: historical cadence comparison

Exploratory, separate from the frozen prospective EXP-002. Before inspecting strategy
returns, fix the first 16 complete paired blocks from the earliest usable point-in-time
NSE data, excluding the entire EXP-001 panel. The original February 2024 proposal failed
before calculating returns: legacy EQ bars through July 5 had no exchange instrument ID.
No identity joins were relaxed. Panel decisions run from 2024-07-08 through 2025-11-20;
first signal on 2024-08-07, first open on 2024-08-08, terminal open on 2025-11-21.
Use the observed NSE Bhavcopy calendar corroborated by exact-date MII;
this is not a fully independent calendar audit. The extra MII date 2024-05-25 was an
[NSE CM mock session](https://nsearchives.nseindia.com/content/circulars/CMTR62155.pdf).

Use the prospective rules for universe, sizing, nested dates, costs and NIFTYBEES.
Report gross and 25 bps net, the 20-versus-five-session paired 95% block bootstrap interval,
and separate evidence for unresolved positions. Historical action responses are local-only;
normalize them using the existing NSE parser and resolve exact ex-date identity before
building the EQ panel. When the filing ISIN matches the prior-session EQ row and the
same symbol and instrument ID have a different ISIN on the ex-date, clear the filing's
predecessor ISIN for canonical ex-date resolution. The untouched response retains it.
Other disagreements remain unresolved. Dividends and unmodeled noncash distributions are
not included.

For this exploratory study only, a held position with no verified next mark, or with an
unmodeled split/bonus, demerger or consolidation while held, is removed on the first
affected open. Report two hypothetical treatments: zero recovery (primary), and recovery
at the last adjusted open (sensitivity). Neither is a market fill or a bound. A candidate
with an unmodeled action effective at its entry open remains cash. No candidate or block
is dropped after observing returns, and both books use the same rules. Use verified sell-only
EQ-to-BE exits where available and no unmodeled action interferes.

Evaluate directional evidence only if the net advantage has the same sign under both
mark treatments; do not claim prospective confirmation even if intervals exclude zero.

## Reproduce

Save the two NSE equity-action responses [2024](https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=05-02-2024&to_date=31-12-2024)
and [2025](https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date=01-01-2025&to_date=14-12-2025)
as `actions-05-02-2024-31-12-2024.json` and `actions-01-01-2025-14-12-2025.json`
under `data/experiments/exp_002_historical_inputs/`. Keep the original responses
local and verify their hashes against the run manifest; a later download may differ.

```bash
uv run python -m indian_equity_ai.research.historical_cadence_inputs
uv run ieal build-research-inputs-eq-panel --start 2024-07-08 --end 2025-11-20 \
  --actions data/experiments/exp_002_historical_inputs/corporate_actions.csv \
  --resolutions data/experiments/exp_002_historical_inputs/resolutions.csv \
  --output-dir data/research_inputs/exp_002_historical
uv run python -m indian_equity_ai.research.historical_cadence
```
