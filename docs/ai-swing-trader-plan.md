# AI swing trader: implementation and validation plan

**Status: proposed engineering handoff, not an approved strategy.** Start with
ST-01. All `ieal swing` commands, files under `swing/` and numerical policies
below are targets, not existing features or empirical results.

## Product and first decision

After each NSE cash session, review existing positions, scan liquid shares,
and produce a short, evidence-backed list of proposed actions for the next
session. Explain why each trade qualifies, what would invalidate it, what
the risk rules allowed, and what happened to yesterday's decisions. An empty
list is a valid result. Missing evidence or a failed model is **not** a
successful "nothing to buy" decision.

The first question is deliberately narrow: **does letting an AI reject
breakout candidates improve net portfolio returns over taking the same
ranked signals mechanically?** This isolates one decision. The model cannot
invent symbols, resize positions, change exits or overrule a veto. Later
experiments can test AI exits, not both changes at once.

The first deliverable is a working offline day-in-the-life demo, not another
data platform. The first useful real-data output is a dated watchlist with
rejections and a coverage report, even if execution evidence is unavailable.
Neither demonstrates an edge.

### Scope and decisions for the owner

The [charter](project-charter.md) governs. Preserve existing ingestion,
canonical semantics, experiments, holdouts and delivery rules. Do not wait
for EXP-002/003 to finish to develop on synthetic data. Do not inspect their
sealed results, reuse their future windows as independent evidence, or
change their schedulers. Coordinate evaluation dates before collecting
scored observations. Reuse the [swing proposal](swing-trading-proposal.md)'s
timing and accounting safeguards; its portfolio controls answer a different
question.

On current `main`, reuse `reference/swing_calendar.py`, `swing_preflight.py`
and `swing_versions.py` for ST-02. The [pilot audit](swing-pilot-window.md)
was blocked by missing timing evidence; do not turn those dates into scored
decisions. Start ST-04 from `research/swing_synthetic.py` and its fixtures,
not a second independent ledger. Synthetic events do not establish real fills.

Record each decision with date, owner, alternatives, rationale, affected
versions and enforcing tests. Proposed defaults are for fixture development
only until approved:

| Decision | Required before | Choice to record |
| --- | --- | --- |
| ST-D1 | Changing roadmap or running a persistent paper book | Make the daily trader a product goal; retain Phase 8's evidence prerequisite or explicitly amend it for an operational-only paper pilot. No implicit exception. |
| ST-D2 | Real-data decisions | EQ-only pilot, eligibility and evidence sources, cutoff, signal, shortlist size and how to treat incomplete observations. No change to default EQ + SM membership. |
| ST-D3 | Model access | Approved local model or provider, data rights, fields permitted to leave the machine, retention, model revision, latency and spend ceilings. Default offline; never send private data or credentials. |
| ST-D4 | Implementing market simulation assumptions | Risk limits, order sequencing, price/volume constraints, costs, settlement, corporate actions, marks and exit policy. |
| ST-D5 | Scored evaluation | Freeze comparison, calendar, sample minimums, stress scenarios, statistics, failure policy and success criteria. Approve promotion separately. |

No broker credentials, live order adapters, leverage, shorting, derivatives
or automatic self-modification. A profitable simulation does not change this.

## Technical design

Use Python 3.12, Polars for rolling features, Pydantic v2 for strict versioned
records, Typer for orchestration and pytest for offline checks. Add
`src/indian_equity_ai/swing/` and register its Typer app once in `cli.py`.
Keep business logic independent of CLI, filesystem, model calls and wall
clock. Pass explicit `as_of`, session calendar, policy and prior state.
Start with files; no service, vector database, agent framework or web UI.

```text
immutable observations -> cutoff snapshot -> ranked candidate packets
                                       |-> mechanical accept-all
                                       |-> AI accept/reject per candidate
                      same risk code, separate cash and positions
                                -> next-session intents
observed later events -> modeled fills -> ledger -> daily review -> report
```

**Two clocks.** At the close of T, first reconcile earlier intents using
events now observable, then mark and review holdings, then decide for the
next actual session. A daily archive may reveal the opening price only after
the close. Record both event time and observation time; never claim a
real-time fill. The decision function has no handle to the next bar.

### Interfaces to freeze in ST-01

| Record | Required content and invariants |
| --- | --- |
| `Snapshot` | Session, timezone-aware cutoff, calendar/version, source hashes, effective and known-at times, exact identity `(exchange, segment, ISIN, series)`, dated symbol/instrument ID, membership, evidence status and rejection reasons. |
| `Candidate` | Snapshot ID, identity, prior range high, adjusted close, breakout score, trailing turnover, rank, raw reference close, evidence IDs. Preserve excluded rows separately. |
| `Review` | Candidate ID, `accept` or `reject`, reason codes, short thesis, invalidation condition and supporting packet IDs. Model metadata supplied by caller, never by model. `unavailable` is a separate system status. |
| `Intent` | Book, decision ID, identity, side, integer quantity, reason, earliest attempt session, expiry or retry policy, policy hash and risk checks. Only risk code emits intents. |
| `Event` | Stable ID, book, sequence, parent intent/lot, effective and observed times, type, quantity, raw price, fees, cash movements, evidence and modeled status. Money in integer paise with explicit rounding. |
| `DailyReport` | Run status, coverage funnel, held positions and due exits, ranked reviews, risk vetoes, attempts, cash, exposure, exceptions, next actions and comparison where estimable. |

Use `data/processed/swing/<protocol>/<session>/<run-id>/` (ignored locally).
Write `manifest.json`, `snapshot.parquet`, `candidates.parquet`,
`reviews.jsonl`, `intents.jsonl`, `events.jsonl`, `state.json` and `report.md`
as applicable. Commit only synthetic fixtures and expected outputs. Manifest:
schema, code revision and dirty diff hash, input versions, cutoff, config,
prompt/model hashes, prior state hash, output hashes and status. Hash sorted,
canonical records, excluding runtime telemetry; raw inputs retain byte hashes.
Never overwrite a published session. One writer per protocol; stage locally,
validate, then atomically publish a completed directory. A replay reads
recorded reviews, never asks a model to reproduce its previous text.

## Work packages (one reviewable PR each)

### ST-01 - Offline daily decision demo (start here)

Add `contracts.py`, `daily.py`, `cli.py`, `tests/swing/` and a tiny synthetic
fixture. Wire a supplied shortlist, scripted reviewer and prior positions into
a pure report builder. Show one accepted idea, one rejection, one due exit
and the next session's review of a prior decision. No fills or performance.
Print `DEMO / SCRIPTED` prominently. Keep the report renderer when replacing
the stubs. Do not build a generic simulator first.

**Pass:** `uv run ieal swing demo --output-dir <new-dir>` runs offline from
a clean checkout. A Typer `CliRunner` test checks the actual report against
a hand-written golden example. A second fixture shows zero candidates, a
third shows missing inputs as blocked with nonzero exit. Two fresh runs
produce identical decision hashes. Reject unexpected schema fields.

### ST-02 - As-of scanner (after ST-01; ST-D2 for actual decisions)

Implement `snapshot.py` and `scanner.py`. Read existing NSE CM all-series
data, `reference/point_in_time_universe.py`, `security_identity.py` and
`adjusted_returns.py` outputs where their provenance permits. Start from
dated membership, left join observations and count every rejection. The
existing EQ research panel requires a trade-date match; using it as the
candidate list would silently condition decisions on tomorrow. The ingestion
calendar lists candidate dates, not proof of actual sessions.

Align ST-D2 with the provisional 20:00 Asia/Kolkata cutoff in
[SW-D01](decisions/SW-D01-swing-evidence-policy.md), verified exchange calendar including
special sessions, ordinary EQ shares only, 21 consecutive valid sessions,
positive OHLC, volume and turnover, mean turnover >= INR 100 million over
the 20 sessions **before** T. Use only split/bonus adjustments supported by
versions known by cutoff. Require adjusted close T strictly above the prior
20 adjusted highs' maximum. Rank by `close / prior_high - 1` descending,
then canonical identity ascending; keep at most 30, never pad. Capture
source versions prospectively if historical availability cannot be proved.
Date-only inputs can produce a labeled diagnostic, not actionable intents.

**Pass:** `swing scan --as-of YYYY-MM-DD` reports membership -> usable ->
liquid -> breakout -> shortlisted counts and exclusion reasons. Hand-check
prior high 100, close 101, today's high 105 qualifies; close 100 does not.
Test missing sessions vs missing rows, symbol reuse, split, late revision,
wrong series and ties. Mutate every future bar and shuffle input order:
today's packet hashes must not change. Audit one local session against source
rows, including a rejected identity. Missing essential feed blocks the run.

### ST-03 - AI selection (after ST-01; integrate ST-02; ST-D3 for provider)

Implement `reviewer.py` with `review(candidate_packet) -> Review`, scripted,
recorded and opt-in model adapters. Use a versioned prompt and structured
output. Give the model only dated, numbered facts from the same snapshot,
including trailing price context. No tools, web lookup, future outcomes or
portfolio P&L. Start without news. Require one matching decision per ID,
known reason codes and valid evidence references; forbid numeric orders.
Render prices from source records, not prose. Validate factual claims on a
small manually labeled packet set before relying on explanations.

Cache by packet, prompt, schema, model revision and decoding settings.
Bound requests by time, calls and cost; retry transient failures at most
once within budget. Record latency, usage, validated response and failure
reason. On unresolved failure suppress new AI entries for the session,
continue mandatory exits, flag degradation and retain the baseline. Do not
silently substitute mechanical acceptance or reroll a rejection.

**Pass:** `swing review --snapshot <path> --reviewer recorded` reproduces
the fixture without network access. Test invented IDs, unsupported evidence,
duplicate/missing answers, malformed JSON, timeout, budget exhaustion and
instructions embedded in evidence. An approved model smoke run reports
validity, citation accuracy, repeated-decision agreement, latency and cost
separately from returns. A valid response is not proof of good selection.

### ST-04 - Risk and ledger (after ST-01 and ST-D4; parallel with ST-02/03)

Implement `risk.py`, `ledger.py` and `execution.py` as pure transitions.
Propose INR 1 million per independent book, no borrowing or pyramiding,
ten positions maximum, 10% of verified prior NAV per new slot. Size whole
lots at decision close with fee reserve, cap by settled cash and approved
participation limit. Process in rank order. Recheck limits at the open;
cancel rather than increase size, chase a gap or replace a failed entry.
These are exposure caps, not guaranteed loss limits.

Apply supported effective actions and settlements, then exits before
entries. Attempt entry once at next verified open; exit five exchange
sessions after actual entry, not five calendar days. Use raw opens, adverse
tick rounding, approved slippage and dated side-specific fees. Require
tradability, opening capacity and restriction evidence; daily volume alone
cannot establish a fill. Distinguish known non-fill from unknown execution.
Retry blocked exits without freeing the slot. No reuse of unsettled cash.
Unsupported held actions, unknown fills or missing marks block performance
and new risk; retain holdings and log required exits. No intraday stop or
target inferred from daily bars.

**Pass:** hand-computed golden ledger: with zero fixture costs, INR 10,000
cash, buy 10 at 100, mark 105 -> cash 9,000, NAV 10,050; sell at 102 ->
9,000 available plus 1,020 receivable until settlement. Repeat with nonzero
fees and reconcile every event. Test holiday, gap, cash contention, locked
open, blocked exit, split, stale mark and duplicate event. Assert nonnegative
cash/quantity, no duplicate lots and NAV = settled cash + receivables +
marked holdings minus liabilities. Verify replay from genesis equals restart.

### ST-05 - Daily loop and operator journal (after ST-02/03/04)

Implement `runner.py` and `report.py`. Run both books on the same immutable
shortlist, before either book's risk filters. Baseline accepts all in rank
order; AI removes rejects without reordering. Each independently fills
available slots from the remaining list under identical rules. Show cash
and exposure differences rather than forcing matched fills. Review every
holding daily: thesis, age, mark, due date, pending exit and reason. AI
commentary cannot change the time exit. Link each outcome to its original
decision, including rejected candidates as separate diagnostics.

**Pass:** `swing replay --fixture <path> --reviewer recorded` spans at least
eight sessions with overlapping positions, a no-trade day and an exit retry.
An accept-all reviewer must produce economically identical books; reject-all
must leave a flat AI book in cash. Inject a crash before publication, rerun,
then attempt concurrent and conflicting runs. Require one committed session,
no duplicate orders and identical state hashes. Refuse a broken hash chain
or skipped session. Demonstrate the journal answers "why this trade?" and
"what changed since yesterday?" without inspecting code.

### ST-06 - Measure incremental value (after ST-05 and ST-D5)

Implement `evaluate.py`. First run development replays for correctness and
cost sensitivity. Historical LLM decisions may reflect memorized outcomes
even with perfect input timestamps; treat them as exploratory. For the
primary test freeze the model, prompts, universe, parameters and code before
new sessions arrive. Capture decisions before the next open. Never reconstruct
missed decisions using hindsight. Keep experiments separate from operations.

Before scoring, register exact start/end, warm-up, last entry, liquidation
tail, sample size based on desired precision, minimum distinct decisions and
trades, allowed outages, cost/impact stress and seed. Use chronological
development and evaluation windows, flat starts and no overlapping lots
across splits. A changed model or protocol starts a new version, not a
retroactive repair. Monitor operational health, not interim winners.

Primary metric: mean paired daily difference `AI net NAV return - baseline
net NAV return` on a common close grid, including cash days, non-fills and
model outages. Include incremental model expense in AI net returns and show
it separately. Proposed uncertainty: paired 20-session moving-block bootstrap,
5,000 seeded draws. Also report compounded net returns, maximum drawdown,
turnover, exposure, trade count, acceptance rate, cost attribution and a
broad-market total-return comparison with its different basis disclosed.
Compare with an exposure-matched random veto as a diagnostic for merely
holding more cash.

**Pass:** `swing evaluate --protocol <path> --runs <dir>` matches hand-built
paired returns, preserves zero days, rejects misaligned dates and refuses
early unsealing. Unknown required marks or incomplete liquidation mean
`NOT_ESTIMABLE`; insufficient sample or an interval crossing zero means
`INCONCLUSIVE`. Proposed advancement requires positive absolute net return,
lower 95% bound above zero, agreed drawdown limit respected and positive
incremental return under adverse costs. Otherwise retain the result and do
not promote. Correct software can deliver a negative research result.

### ST-07 - Supervised paper operation (after ST-05 and explicit ST-D1 gate)

Under the current charter require credible evidence from ST-06 and approval.
Only an explicit policy change allows an earlier operational pilot. Use the
same runner, not a second implementation. Schedule `swing daily --as-of
YYYY-MM-DD --mode paper` after cutoff with a single writer, stale-input
alarm, manual pause for entries and next-session reconciliation. Capture
inputs before cutoff. Provide a read-only `swing status` showing last complete
session, data age, outstanding exits, spend and recovery instructions.

**Pass:** rehearse late publication, model outage, restart, corrupt state
and missed schedule. Pause on reconciliation mismatch, restore the last
verified state and replay recorded events before resuming. Require zero
duplicate events, unexplained cash differences or unreviewed holdings over
the approved rehearsal period. Verify no order-routing capability exists.

## Validation and handoff for every agent

Existing checks from the repository root:

```bash
uv sync --extra dev
uv run ruff check .
uv run pytest
uv run ieal verify-research-integrity
```

During development run `uv run pytest -q tests/swing/` once ST-01 adds
that directory. CI runs Ruff and pytest offline; keep provider calls and
private market data out of CI. The last command is a **local-data** gate
that also runs Ruff and pytest. Inspect `data/research_integrity/summary.json`
and explain warnings. Missing archives mean blocked local validation, not
a pass. This gate checks existing research inputs, not swing timing or fills.
Each package must also run its own acceptance example above (prefix `swing`
with `uv run ieal`). Never update golden outputs just to clear a failure.

Each PR should leave the next agent: package ID and dependencies, approved
decision IDs, changed interfaces, exact reproduction command, expected vs
observed output, before/after counts or hashes on the same fixture, failures
and open questions. Include a representative redacted report, not raw data.
Explain every changed historical decision by input, policy or bug fix.
Do not merge without approval.

**Defer until the baseline works:** sector/regime context, time-stamped news
and catalysts, model-directed early exits, stop simulation and dashboards.
Introduce one change at a time against the previous frozen version. For
example, test AI early exits on identical entries with a fixed maximum
holding period and mandatory risk exits; never allow the model to postpone
an exit. If AI adds no measurable value, retain the scanner and journal
without paying for an unnecessary model.
