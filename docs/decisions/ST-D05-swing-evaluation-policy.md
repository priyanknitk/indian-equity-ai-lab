# ST-D05: Swing incremental-value evaluation policy

**Date:** 2026-12-14 (IST).
**Status:** Policy approved; calendar dates remain unsealed and pending a
qualified evidence window.
**Scope:** ST-06 research evaluation. This record does not authorize paper
promotion.

## Decision

Approve the implementation defaults:

- Paired daily net return difference:
  `AI net NAV return - mechanical baseline net NAV return`.
- Common close grid including zero-return/cash days, non-fills and AI outages.
- Include incremental model expense in AI net return and report it separately.
- Require at least 20 paired sessions, five distinct decisions and five closed
  trades.
- Complete terminal liquidation; unknown required marks or unsettled proceeds
  produce `NOT_ESTIMABLE`.
- Paired 20-session moving-block bootstrap with 5,000 seeded draws.
- Report compounded returns, drawdown, turnover/exposure, trade count,
  acceptance, cost attribution and a broad total-return comparison with basis
  differences disclosed.
- Positive-result proposal requires positive AI absolute net return, lower
  95% paired bound above zero, maximum AI drawdown at or below 20%, and
  positive incremental return under the registered adverse-cost scenario.
- A confidence interval crossing zero, an undersized sample or an absent
  result is `INCONCLUSIVE`, not a promotion.
- A negative eligible research result remains a valid deliverable.

## Freeze requirements

Before the confirmatory run, the owner must freeze in a versioned protocol:

- Actual exchange sessions and prospective start/end.
- Feature warm-up, last entry and terminal liquidation tail.
- Calendar/version/model/prompt/code/input hashes.
- Random seed, exact block size and sample eligibility.
- Allowed outages and missing-data handling.
- Adverse cost/capacity scenarios and broad-market benchmark.
- Explicit paper-promotion approval as a separate decision.

The record approves policy defaults, not unseen evaluation dates. No dates may
be selected by inspecting returns, and no missed prospective decision may be
reconstructed with hindsight.

## Alternatives rejected

- Dropping zero/cash days.
- Using historical LLM text as confirmatory evidence.
- Extending a sample or switching horizons after viewing interim results.
- Treating valid software output as economic evidence.
- Interpreting a zero-crossing interval as success.

## Enforcement

`ieal swing evaluate`, `EvaluationProtocol`, `EvaluationResult` and ST-06 tests
enforce hash binding, aligned dates, complete liquidation, model cost,
bootstrap and verdict gates.
