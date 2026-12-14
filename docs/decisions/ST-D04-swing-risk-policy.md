# ST-D04: Swing risk and simulated execution policy

**Date:** 2026-12-14 (IST).
**Status:** Approved for research simulation only.
**Scope:** ST-04 and ST-05 modeled books. No live fills or broker instructions.

## Decision

Approve the plan defaults:

- INR 1 million independently funded baseline and AI books.
- Long-only NSE CM EQ, no leverage, shorting, pyramiding or position increase.
- Maximum ten positions and 10% of verified prior NAV per new slot.
- Whole lots, settled cash only, and explicit fee reserve.
- Process settlements and supported actions, then exits, then rank-ordered
  entries.
- Attempt each accepted entry once at the next verified session open.
- Cancel rather than chase a gap, increase size, replace a failed entry or
  reuse unsettled proceeds.
- Exit five exchange sessions after actual modeled entry. A blocked exit
  remains pending and retries at later verified opens.
- Require exact identity, tradability, tick/lot, opening capacity and mark
  evidence. Daily volume does not prove an open fill.
- Distinguish known non-fill, unknown evidence and modeled fill.
- Missing required marks, unresolved actions or unsupported settlement terms
  block NAV/performance and new risk.
- Cash earns zero. No intraday stop or target is enabled.

An explicitly labeled historical small-trader scenario may model fills only
when quantity is no more than 1% of the next session's observed total volume,
the identity is ordinary EQ, and 10 bps adverse entry and exit slippage is
applied. Daily volume is a capacity proxy, not opening-auction depth. Such
quotes use `modeled_small_trader` status and every event remains modeled.
Fees must still be stated explicitly; the first diagnostic uses zero fees and
is not a net-return claim.

## Costs and scenarios

The implementation accepts dated side-specific fee, tick, lot, capacity,
slippage and settlement inputs. No numeric fee schedule, capacity proxy or
settlement convention is approved by inference. A positive historical or
simulation result cannot be presented as net until applicable dated fee and
settlement schedules are supplied and versioned.

## Alternatives rejected

- Same-close execution.
- Gap chasing or automatic substitution.
- Reusing proceeds before settlement.
- Treating daily volume as opening capacity.
- Silently rounding fractional splits or unsupported corporate actions.
- Disappearing, cashing out or extending a blocked exit.

## Enforcement

`RiskPolicy`, `Intent`, `OpenQuote`, `Event`, pure `risk.py` transitions and
`ledger.py`, plus the ST-04/ST-05 invariant tests, enforce this policy.
