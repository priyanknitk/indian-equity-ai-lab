# Project charter

## Purpose

Indian Equity AI Lab is a research platform for discovering and evaluating
systematic investment strategies in Indian equities, primarily NSE-listed
securities.

Its purpose is to reconstruct historically defensible evidence, form precise
hypotheses, and determine whether an effect is persistent, economically
meaningful, and realistically implementable. A well-documented failed strategy
is a useful research result. A strong-looking backtest caused by leakage,
survivorship bias, incomplete identity handling, overfitting, or unrealistic
execution is a failure.

The project is not a live trading platform, investment-advice product, or a
system optimized to generate attractive historical returns. Research
infrastructure must remain separate from future paper-trading or execution
systems.

## Long-term objective

Build the capability to answer, reproducibly:

1. Which securities could a researcher legitimately have considered at a
   particular historical point in time?
2. How should raw observations and corporate actions produce adjusted prices and
   returns?
3. What information-supported hypothesis is being tested?
4. How was the universe, signal, portfolio, and execution timing defined?
5. Does the result survive costs, out-of-sample evaluation, parameter variation,
   alternative universe definitions, and statistical scrutiny?
6. What evidence supports or contradicts the hypothesis, and what assumptions
   limit the conclusion?

The system must make it difficult for developers and researchers to fool
themselves with historical data.

## Non-negotiable principles

### Data integrity

- Raw market data is immutable and unadjusted.
- Adjusted prices and returns are derived and separately versioned.
- Preserve source URLs, observation and retrieval dates, schema versions,
  hashes, source-row references, and transformation methodology where
  available.
- Do not silently combine providers or exchange series.
- Exchange or provider provenance is evidence of observation, not proof that
  an observation is suitable for every research question.

### Point-in-time correctness

- Avoid look-ahead and future-data leakage.
- Distinguish observation date, trading/business date, publication date, and
  information availability.
- Use explicit as-of semantics for status, identity, liquidity, and
  corporate-action data.
- Do not fill past status or eligibility from later observations.
- Represent missing, unknown, and conflicting evidence explicitly.

### Identity correctness

- Use canonical security identity and ISIN where reliable.
- Symbols are time-dependent exchange labels, not permanent identifiers.
- Preserve NSE series as part of identity and eligibility logic.
- Use explicit symbol-transition evidence or exact date-stamped identity
  evidence.
- Do not infer listing or delisting dates from first or last market observations.
- A missing Bhavcopy row is not delisting evidence.

### Research discipline

- Every experiment has a written hypothesis and explicit evaluation criteria.
- Separate facts, observations, research policy, modeling assumptions,
  hypotheses, and empirical findings.
- Predefine a reasonable experiment matrix and preserve failed configurations.
- Evaluate out of sample and account for costs, liquidity, market impact, and
  selection effects.
- Favor robustness and economic plausibility over the highest historical
  return or Sharpe ratio.

### Engineering discipline

- Prefer small, independently testable modules.
- Keep domain models separate from ingestion, storage, and CLI code.
- Produce deterministic, reproducible outputs.
- Add tests for semantic invariants, not only happy paths.
- Avoid premature abstraction and dependencies without a clear need.
- Keep documentation synchronized with behavior.
- Never weaken identity, provenance, or data-quality constraints to improve
  reported coverage.

## Current foundational assets

The project currently maintains or supports:

- TejHQ historical NSE EQ data.
- Official NSE CM all-series Bhavcopy archives and normalized date-partitioned
  data.
- Date-stamped identity and MII security-status observations.
- Explicit NSE symbol transitions.
- Corporate-action events, importer, identity resolution, and split/bonus
  adjustment factors.
- Data-quality, identity-gap, MII-coverage, and adjustment audits.
- Point-in-time universe construction under an explicit series and eligibility
  policy.

User-reported run counts are operational observations, not permanent repository
facts. Before relying on counts or coverage claims in a new decision, inspect the
current repository and reproduce the relevant audit.

## Roadmap

### Phase 1 — Point-in-time investable universe

Reconstruct historical membership from point-in-time evidence.

Required concerns:

- Canonical security identity and exact-date symbol/series observations.
- Point-in-time MII eligibility evidence.
- Explicit series policy and identity-conflict handling.
- Separate eligible, ineligible, unknown, and conflict states.
- Market availability kept separate from listing/status eligibility.
- Optional tradability filters as a separate derived layer.
- Coverage, uncertainty, and provenance reporting.

Exit criterion: universe membership can be reproduced from exact-date evidence
without using future information or inferring negative status from missing rows.

#### Approved defaults

- **Decision timing:** after close T, for the next locally observed NSE trading
  session.
- **Default series:** `EQ` and `SM`; all other series remain excluded unless an
  explicit policy includes them.
- **Membership evidence:** exact MII snapshot with normal-market eligibility
  `1` and deletion flag `N`. Suspended or otherwise not-allowed securities are
  ineligible; status/eligibility contradictions are conflicts.
- **Tradability:** optional and disabled by default. Base membership is never
  changed by a missing trade, price, volume, or liquidity observation.

Any future change to these defaults is a consequential research decision and
requires an explicit research decision record.

### Phase 2 — Corporate-action-aware prices and returns

Build transparent raw, split/bonus-adjusted, and total-return series.

Required concerns:

- Split and bonus adjustment boundaries and compounding.
- Explicit dividend reinvestment and tax methodology.
- Separate treatment of rights, mergers, demergers, and other complex events.
- Raw prices preserved; derived series traceable to event inputs.
- Missing-bar and discontinuity diagnostics.

Exit criterion: a return series can be generated with a documented methodology
and traceable corporate-action and source-price evidence.

### Phase 3 — Research and experimentation framework

Create a small composable API and experiment record for:

- hypothesis and universe definition,
- data version and range,
- signal definition and ranking,
- portfolio formation and rebalancing,
- execution and transaction-cost assumptions,
- benchmark and evaluation metrics,
- in-sample and out-of-sample methodology.

Exit criterion: an experiment can run deterministically from configuration and
produce a complete report.

### Phase 4 — First strategy experiments

Begin with simple, economically interpretable hypotheses. The initial candidate
is **EXP-001: cross-sectional momentum with volume confirmation**.

Predefine a bounded matrix of momentum, skip-period, volume, liquidity,
portfolio-breadth, and rebalance choices. Preserve failures. Do not perform an
unrestricted search for the best historical configuration.

Other hypotheses, including reversal, breakout, sector-relative momentum, and
event effects, remain candidates rather than assumptions of market
inefficiency.

### Phase 5 — Portfolio construction and realistic backtesting

Add position sizing, portfolio constraints, cash and turnover accounting,
execution timing, realistic costs, slippage, liquidity participation,
concentration limits, and corporate-action effects on holdings.

A signal formed after close T may not be executed at the same close unless a
realistic closing-auction model is explicitly established.

### Phase 6 — Robustness and statistical validation

Require:

- walk-forward and rolling out-of-sample tests,
- parameter and cost sensitivity,
- market-regime analysis,
- universe-definition and survivorship checks,
- liquidity/capacity analysis,
- multiple-testing and selection-bias awareness,
- suitable bootstrap or equivalent statistical validation.

A strategy is not credible merely because it has the highest historical Sharpe
ratio. It must be stable, economically plausible, and realistically
implementable.

### Phase 7 — Research observability

Add experiment registries, run comparison, data-quality monitoring, exposure
and drawdown diagnostics, and reproducible reports. Dashboards must expose
methodology and assumptions rather than hide them behind presentation.

### Phase 8 — Paper trading

Paper trading is optional and comes only after credible research results. It
may validate signal timing, data latency, operational failures, execution
simulation, and reconciliation.

Live-money execution is outside this project unless approved as a separate
project with separate controls and responsibility.

## Research decision records

Consequential decisions must have a durable record containing:

- decision ID and date,
- context and affected research semantics,
- alternatives considered,
- chosen approach and rationale,
- consequences and limitations,
- tests or audits that enforce the decision.

Keep verified exchange facts, observed data, policy choices, modeling
assumptions, hypotheses, and empirical findings distinct. Do not later present
an assumption as an exchange fact.

## Operational autonomy and approval

The engineering agent may independently:

- investigate data and design options,
- fix clear implementation bugs,
- improve localized tests and documentation,
- add diagnostics and reproducibility controls,
- propose experiments and follow-up work.

Approval is required before:

- changing canonical identity semantics,
- changing universe eligibility or series defaults,
- introducing assumptions that affect historical membership,
- changing corporate-action methodology,
- introducing execution or transaction-cost assumptions,
- relaxing data-quality checks,
- redefining experiment semantics,
- merging a feature into `main`.

## Delivery workflow

For each milestone:

1. Inspect the repository and current evidence.
2. Define a small vertical slice and identify semantic decisions.
3. Request approval for consequential choices.
4. Implement incrementally on a feature branch.
5. Add semantic tests and documentation.
6. Run Ruff and the full test suite.
7. Run a representative local audit or sample.
8. Report limitations and open decisions.
9. Create a pull request; do not merge without explicit approval.

## Definition of success

The project succeeds when every result can be traced through:

- available information and as-of timing,
- eligible securities and series,
- canonical identity and corporate actions,
- signal and portfolio methodology,
- execution and cost assumptions,
- out-of-sample and robustness evidence.

The goal is not merely to generate a profitable-looking historical result. The
goal is to make it difficult to mislead ourselves with historical data.
