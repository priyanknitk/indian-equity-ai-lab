# Systematic swing trading: technical proposal

**Status:** Proposed, not an approved execution policy or experiment protocol.
**Scope:** NSE cash equities, long-only, daily OHLCV, no leverage or derivatives.
Research first, then frozen prospective observation, then paper trading. No
broker integration, live-order capability, or change to any existing experiment.

## What is already usable

| Asset | Reuse unchanged | Boundary |
| --- | --- | --- |
| [Charter](project-charter.md) and [architecture](architecture.md) | Research decision records, ingestion/derived-data separation, deterministic experiments and publication discipline. | The swing path is additive, not a rewrite of the portfolio research path. |
| [NSE CM all-series ingestion](nse-all-series-ingestion.md) | Immutable archives, normalized OHLCV, traded value, trades, source session, identity, row fingerprints and declared market lot where populated. | Daily volume is not opening depth; archive retrieval does not prove historical publication at a particular time. |
| [Point-in-time universe](point-in-time-universe.md) and [identity](security-identity.md) | Exact-date MII membership states, EQ + SM defaults, distinct availability, dated identity and explicit transition rules. | Date alignment is not timestamp availability. Optional liquidity filters are not an execution-status feed. EQ alone does not establish ordinary-share classification. |
| [Action resolution](corporate-actions.md) and [adjustments](adjusted-prices-returns.md) | Exact action identity, split/bonus factor math and boundary audits. | No new action methodology is implied. Feature adjustment and held-share/cash accounting are different operations. |
| [EQ research panel](research-inputs-eq-panel.md) | Provenance, exact joins, raw-versus-adjusted comparison, coverage and reproducibility baseline. | Rows require prior decision-date eligibility *and* an exact matching trade-date bar. The panel omits unsuccessful joins, is EQ-only, and applies resolved factors over the build window rather than point-in-time feature vintages. Use it for reconciliation, not as the candidate denominator, as-of feature store or fill feed. |
| [Research integrity gate](research-integrity-gate.md) | Run unchanged and retain its verdict and inputs in each research bundle. | Its provenance, rebuild, KMEW and provider regression checks do not certify swing-specific evidence or fills. Add a separate swing preflight; require both. |

[EXP-001 v2](../experiments/exp_001_momentum_volume/results_v2/report.md) did
not substantiate incremental volume confirmation in that sample; preserve the
negative result rather than borrowing a volume indicator. The
[EXP-002 historical study](../experiments/exp_002_rebalance_cadence/historical_v1/report.md)
showed material fee and unresolved-mark sensitivity, not prospective
confirmation. Its follow-ups and the
[frozen prospective protocol](../experiments/exp_002_rebalance_cadence/README.md)
remain separate. Existing period runners and the narrowly verified EQ-to-BE
exit are useful test precedents, not default swing execution rules. Do not
reuse occupied experiment IDs; `SW-*` below are proposal labels only.

## Data gaps and fail-closed policy

| Gap | Required evidence and handling |
| --- | --- |
| Decision and execution clocks | Independently source the actual NSE CM session schedule, including exceptional sessions and the order/open phases. Reconcile it to local source partitions. An expected session without a partition is a coverage failure, not permission to skip to the next file; a missing symbol bar in a present partition is not a calendar event. Freeze an explicit exchange-local cutoff after close (`Asia/Kolkata`); store instants with timezone and normalize for joins. |
| Point-in-time observability | Version the evidence payload by hash and retain effective session/time, publication time and its proof, retrieval/capture time, and revision lineage. For historical replay accept verified publication of the **same version** by cutoff or independently evidenced contemporaneous capture; for prospective replay require actual capture by cutoff. Date-only observations, import timestamps and late retrieval without earlier version proof cannot establish timely availability. Missing/late evidence remains unknown; contradictions remain conflicts. Keep the base universe result intact and record the as-of decision separately. |
| Tradability and classification | Audit exact-session instrument class and explicit dated restrictions: suspensions/halts, permitted order phase, price bands/circuit locks, auction/dealing restrictions, series migrations, tick and lot rules. Separate what was known at decision from what was effective at the attempted open. Do not use an after-close same-session snapshot as pre-open evidence. Missing required open evidence prevents crediting a fill; missing or ambiguous classification prevents new entry. Never infer listing/delisting from first/last bars or missing Bhavcopy rows. |
| Liquidity and prices | Use exact-series observed turnover, shares and trade counts with complete trailing session windows and provenance. Audit the availability and coverage of open/auction volume, quote data or exchange-backed restriction evidence. A daily bar cannot prove queue access, spread, available opening quantity or stop path. If opening capacity is not observed, an approved lagged capacity proxy can support **modeled historical scenarios** only; missing essential evidence is not overridden by a proxy. No other series or provider's price as fallback. |
| Corporate actions | Coverage must include feature warm-up through terminal disposition and cover positions and candidate histories, not just traded rows. Obtain timestamped action revisions and resolved event identities. Rebase trailing feature prices only with verified actions effective and known by the cutoff. For holdings, model supported split/bonus events with separately approved entitlement, lot, rounding and settlement rules; capture dividend entitlement and payment only under an approved cash-ledger methodology. Unresolved discontinuities, unsupported rights/mergers/demergers, fractional entitlements or unconfirmed delisting proceeds that affect a held position must block performance publication until resolved under the frozen policy. A known event is not a fill. |
| Costs and settlement | Source dated delivery fee schedules and statutory rules (brokerage, exchange charges, SEBI charges, STT, GST, stamp duty and applicable depository fees), with side, bases, rounding, taxes, effective dates and settlement terms. Separate them from spread/slippage and participation impact. Frozen flat costs in earlier experiments are not calibrated swing costs. Missing schedules block a net claim; uncalibrated assumptions must be labeled scenarios and stressed, not presented as realized fees or fill quality. |

First deliver a return-blind evidence audit by date, source version, series
and reason. Measure calendar completeness, exact MII versus timestamp-usable
coverage, identity/class conflicts, restriction/lot/tick evidence, trailing
liquidity coverage, action resolution, and costs/benchmark coverage. Include
row-level provenance and denominators, especially eligible members without
bars. No usable historical cutoff evidence means no decision-valid historical
result for that interval. Begin append-only capture if necessary; a
date-aligned diagnostic can explain gaps but cannot substitute for validation.

## Architecture and simulator contract

```mermaid
flowchart TD
    A["Existing raw archives, universe, identity, actions and integrity gate"]
    P["Existing EQ panel: reconciliation only"]
    B["Independent calendar and timestamped status, restriction, cost evidence"]
    C["Evidence audit and swing as-of / open-event views"]
    D["Raw-price event simulator and portfolio ledger"]
    E["One frozen historical spec: breakout"]
    F["Robustness and sealed chronological evaluation"]
    G["Frozen prospective shadow capture and evaluation"]
    H["Paper-only operational replay"]
    A --> P
    A --> C
    B --> C
    P -. reconciliation .-> C
    C --> D --> E --> F --> G --> H
```

Keep ingestion adapters in `ingestion/`, evidence and pure as-of views in
`reference/`, event processing and protocol-specific experiments in
`research/`, and checks in `data_quality/`. Use existing Parquet/CSV/JSON
conventions and Typer only as an entry point. No generic strategy engine or
broker abstraction is needed for the first slice. The simulator consumes order
intents; it does not compute a strategy signal or query mutable sources.

| Record | Required contract |
| --- | --- |
| Session and evidence version | Stable session ID, local date, phase times, calendar version. Evidence ID, source/hash/row, instrument key where applicable, effective time, availability proof, capture time and revision. |
| Instrument and decision snapshot | `(exchange, segment, ISIN, series)` plus exact dated symbol and exchange instrument ID. Cutoff, independent membership, market presence, classification, liquidity and decision-tradability states/reasons, source refs, feature values and adjustments as of cutoff. Preserve rejected and unknown candidates. An identity-change event requires explicit continuity evidence; canonical identity rules do not change. |
| Order intent and attempt | Stable IDs linking snapshot, instrument, side, reason (`entry`, `time_exit`, `stop`, etc.), quantity/budget, creation time, intended session/phase, expiry and immutable policy version. Each attempt logs actual session, constraint checks, attempted quantity, and fill, partial fill, reject, expire, or pending disposition with reason and evidence. |
| Fill and ledger event | Fill ID, order/attempt ID, timestamp/phase, integer shares, exact source open or stop evidence, raw execution price, price adjustment for modeled slippage, fees itemized in INR, and explicit `modeled` designation. Append-only cash/settlement, position lot, corporate-action entitlement/payment and mark events. Track available vs unsettled cash, realized and unrealized P&L, cost basis, mark evidence/status, NAV and exposure. |
| Run manifest | Code revision (and exact working diff if diagnostic), dependency lock/environment, config/protocol/calendar and input hashes, dataset availability versions, assumptions, verdicts, random seeds, and output hashes. Stable event ordering and serialization; isolate volatile run metadata from reproducible tables. Never overwrite a frozen bundle. |

**Event order and price rules (proposed).**

1. At close T, create intents from data available by the cutoff. Quantity and
   priority use only that snapshot and ledger state; no T+1 gap, high, low,
   whole-day volume or revised publication conditions the decision. Attempt
   entries once at the next observed, calendar-reconciled session's open.
   Confirm exact identity and phase eligibility before using its source open.
   A gap can change affordability or block a fill; never price at T close.
2. At the open, apply supported effective position actions, settle dated ledger
   items, process exits before entries, then prioritize entries by frozen
   signal score and identity tie-break. Use raw prices, adverse slippage,
   side-appropriate tick rounding and valid lot sizes. The opening model
   validates affordability, price bounds, phase eligibility and per-instrument
   participation without using future daily totals; it cannot turn a blocked
   open into an executable price. Pending exits count against budgets and
   exposure. No short quantities, negative available cash, or automatic order
   substitution. No reinvestment of unsettled proceeds under the proposed
   initial policy. Model partial fills explicitly in the contract; the first
   experiment proposes whole-order fill or cancellation for entries.
3. A planned `H`-session hold exits at the open `H` calendar sessions after
   the actual entry open. A blocked, missing or unaffordable entry expires
   without replacement. A blocked exit stays held and retries at subsequent
   verified opens; it never disappears, becomes cash, or resets its age.
   Don't publish headline NAV/performance with unresolved required marks or
   incomplete terminal liquidation; retain attempts, exceptions and study
   status (`not estimable`), not a selected subset of successful dates.
4. The first experiment uses time exits only. Before any stop-enabled protocol,
   implement a separate, approved OHLC approximation: gap through a sell
   stop uses the worse open reference, not the stop; a later low breach only
   supports a modeled trigger and explicitly conservative fill/slippage
   scenario, not a verified stop-price print. Restricted or unverified
   execution remains pending. If order sequence or same-bar stop/target
   priority is not observable, report ambiguity and use a frozen adverse
   scenario or block that protocol; never pick the favorable ordering.

## Three independent experiment drafts

The following rules are proposed starting values, not tuned parameters.
Each experiment stands alone in separate books; no ensembles, shared capital,
extra confirmation indicators or choosing the best horizon after seeing results.

**Common specification.** Opt in to liquid, evidence-confirmed ordinary
shares in **EQ only** for the first studies, not as a change to the EQ + SM
membership default. SM remains a separately audited research extension.
Require complete exact-identity feature windows, positive observed OHLCV and
turnover across the required sessions, and at least INR 100 million mean
turnover over the 20 sessions strictly before T (candidate threshold).
Use cutoff-qualified split/bonus-adjusted OHLC for features, raw OHLC for
fills/valuation, and the same eligibility rules for all control books.
Signals are evaluated each session after close and enter using the next-open
rules above. No pyramiding, no emergency universe expansion and no stop or
target; timed exits use the stated horizon. Proposal for each horizon/book:
start at INR 1 million, target up to 10% of last verified NAV per new position
with at most ten concurrent positions, use cutoff close and cost reserve to
size whole lots, reject over-capacity or unaffordable orders under the
execution rules, and never redistribute a failed slot that day. Cash earns
zero. Log capacity-constrained candidates separately from market non-fills.
Apply the same dated cost/settlement schedule and adverse slippage/capacity
scenario to each book; numeric model inputs must be approved before results.

| Spec | Falsifiable hypothesis and signal at T | Selection control and horizons |
| --- | --- | --- |
| **SW-BREAKOUT** | Breaking an established range predicts short continuation. Enter if adjusted `close[T] > max(high[T-20:T-1])`, with slices inclusive and excluding T from the range. Rank decreasing by close / prior range high minus one. | Compare to a no-signal eligible book on matched decision dates and slot budgets. Primary **5** sessions; **2, 3, 10** descriptive. |
| **SW-PULLBACK** | A negative three-session move in an established uptrend is a temporary setback. Require `close[T-3] > mean(close[T-22:T-3])` and `close[T] / close[T-3] - 1 < 0`. Rank largest decline first. The trend is fixed before the pullback. | Compare to an uptrend-only book with the identical pre-pullback trend predicate and no pullback rule. Primary **3** sessions; **2, 5, 10** descriptive. |
| **SW-REVERSION** | An unusually sharp one-session decline exhibits short-lived reversal even without a trend filter. Require `close[T] / close[T-1] - 1 <= -3%`. Rank largest decline first. | Compare to a generic down-day book with `close[T] / close[T-1] - 1 < 0`, without the magnitude threshold. Primary **2** sessions; **3, 5, 10** descriptive. |

Controls use a precommitted stable hash of session, identity and fixed seed as
their signal-independent priority, and mirror the count and budgets of the
strategy's entry intents on the same decision dates without matching on
subsequent fills. Each control manages its own holdings, constraints and
shortfalls (report realized exposure differences). Also report uninvested cash
and a separately versioned broad NSE cash-equity total-return index over the
same report dates, as market context rather than a same-open fill benchmark;
identify the valuation-time and dividend-basis differences. Do not use a
benchmark instrument as a substitute for a missing constituent or series.

**Validation and interpretation.** Before evaluating returns, register calendar
dates for a chronological development window, sequential forward validation
windows and one sealed final holdout. Use feature warm-up data before each
split. Purge entry dates ex ante using the maximum nominal horizon and an
explicitly bounded terminal-disposition tail; embargo at least the longest
nominal horizon between scored windows. Start scored books flat. If a delayed
exit remains unresolved at the tail deadline, mark the fold unestimable
rather than dropping the trade or extending into the next fold. Treat
windows used by older research as exploratory, and do not claim
that a later reuse of any exposed date is untouched. If an independent usable
historical window cannot be secured, label historical work exploratory and
reserve confirmatory claims for independently frozen prospective data.

Primary estimand: mean daily net return difference versus the specified
selection control on the common valuation grid, including cash/no-signal days.
Use a paired moving-block bootstrap over ordered portfolio days (proposal:
20-session blocks, 5,000 resamples, fixed registered seed) to account for
overlapping holdings and common market shocks. Report the interval and
stability across folds. A positive lower 95% bound, positive absolute net
performance and no failure under the predeclared adverse cost/capacity
scenario are proposed conditions to advance, not grounds for live trading.
Register minimum usable sessions and signal breadth, severity of stress and
any cross-experiment multiplicity adjustment before opening the holdout; only
the primary horizon is confirmatory per spec. Insufficient evidence or
precision is inconclusive, not license to extend, tune or switch primary
horizons.

Report gross and net compounded returns, daily and trade counts, net
expectancy per closed lot, profit factor (undefined with no gross losses),
drawdown from net NAV, traded notional / average NAV turnover, daily invested
exposure, planned vs realized holding sessions, paired and broad-benchmark
relative performance and uncertainty. Include fees and impact by component,
known non-fills vs unknowns, action/mark exceptions and capacity/exposure
sensitivity. Preserve negative, inconclusive and failed runs with their
manifests, reason counts, ledger and report; do not rank results from invalid
runs.

**Run SW-BREAKOUT first.** Its trigger is a single observable OHLC comparison
with a clear timing boundary. A fixed five-session open-to-open exit exercises
overlapping holdings, gaps, costs and unavailable opens without needing a
stop-path model or extra indicators. It is not a prediction that breakouts
will outperform, and a failure cannot be replaced by the next hypothesis on
the same sealed data under an unchanged significance claim.

## Prioritized milestones and acceptance tests

Each milestone is a separate reviewable change. Keep frozen EXP-001/002 and
other experiment artifacts unchanged, run the existing gate, and record the
milestone's fixture/audit evidence in its PR. Do not merge without approval.

| Priority and dependency | Deliverable and acceptance evidence |
| --- | --- |
| **M0 — proposal and decisions** | Approve scope and decision records before introducing semantics. Review architecture and experiment drafts against the charter; run the existing integrity gate. Accept no trading functionality in this milestone. |
| **M1 — evidence audit and swing preflight** (M0) | Version calendar and source-evidence inventory; produce separately queryable membership, availability, as-of and open evidence plus completeness counts. Test a special session, missing partition vs missing instrument row, late/archive-only revision, eligible-without-bar, wrong series/provider, identity/class conflict and unresolved action. Existing universe and panel outputs stay unchanged; rebuild with pinned inputs and compare hashes. Do not start a results run if required evidence is missing. |
| **M2 — minimal open-to-open simulator** (M1, approved policies) | Synthetic event replay with overlapping positions, whole-lot fills, cash/settlement, scheduled exits, supported action handling, priced fees and terminal checks. Golden ledger tests for next-session gap, price band/no opening evidence, stable contention for cash, prior-session-only sizing and capacity, settlement, exit retries, split/bonus without artificial P&L, and withheld performance on missing marks. Per-event ledger reconciliation and identical replay hashes required. Defer stop execution from this slice; require separate gap/slippage, non-fill and ambiguous intraday-path tests before enabling stops. |
| **M3 — breakout only** (M2) | Register immutable protocol and compare to the no-signal control via the same engine. Test range excludes T, an exact boundary generates no signal, post-cutoff mutations do not affect decisions, all four horizon offsets, score/identity ties, and common-size no-fill handling. A representative manifest-backed historical replay must reproduce decisions, fills and reports, or explicitly record why an estimate is blocked. |
| **M4 — robustness and sealed evaluation** (M3) | Freeze chronological dates, purging, embargo, sample minimums, stress cases, benchmarks and formal criteria before opening sealed data. Test crossing holdings, exact fold boundaries, paired valuation dates, seeded bootstrap and locked holdout access. Include cash/concentration/exposure and capacity diagnostics and report failed scenarios. Independently register pullback or reversion only in later changes, with their own controls and a declared confirmatory error budget. |
| **M5 — prospective shadow validation** (M4, approval to promote) | Freeze the calendar anchor, policy hashes, evaluation length, missing-data and success rules, without affecting existing frozen protocols. Capture inputs, signals and dispositions append-only by cutoff; no interim tuning. Test late/missing feed, duplicate/restart idempotence, tampering and holdout isolation. Evaluate once after the scheduled endpoint; failure/inconclusive evidence is retained. |
| **M6 — paper only** (M5, approval to promote) | Replay the same intents through a paper-only adapter and reconcile cash, orders and holdings on every session. Test outages, restart and duplicate events, mismatched positions and stop-on-reconciliation-failure. Acceptance requires no live endpoint, order routing, broker credentials or real-money side effects. Live readiness is outside this proposal. |

## Decisions requiring approval

These are proposed decision-record topics, not decisions made by this document.
Approve M0/M1 separately from funding or approving an experiment. No strategy
results may be evaluated while the applicable topics remain open.

| Record | Decision and approval point |
| --- | --- |
| [SW-D01](decisions/SW-D01-swing-evidence-policy.md) | Before M1: approve the independently sourced session clock, exact cutoff and source-version evidence rules. Select auditable instrument classification and restrictions sources. Approve EQ-only pilot scope while retaining default EQ + SM; defer SM execution until it has its own evidence and capacity audit. |
| SW-D02 | Before M2: approve raw-open execution rules, tick/lot rounding, entry expiry/partials, exposure and sizing, settlement, and exit retry/terminal and mark policy. Approve any explicit sell-only successor rule separately; proposal defaults to no cross-series fills. |
| SW-D03 | Before M2: approve action taxonomy and supported ledger treatment, dated costs, opening participation evidence/proxy and adverse slippage strategy. Approve a stop model only for a future stop-enabled slice. |
| SW-D04 | Before M3/M4: approve the breakout thresholds, sizing and controls, benchmark series, exact chronological calendar, stress levels, statistical decision and minimums. Pick dates from the return-blind audit, not from performance. Approve independent freeze and paper promotion separately when their prerequisites are met. |
