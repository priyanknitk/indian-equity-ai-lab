# ST-D02: Swing scanner pilot policy

**Date:** 2026-12-14 (IST).
**Status:** Approved for fixture development and a source-qualified research pilot.
**Scope:** ST-02 scanner semantics. This does not approve a trading signal, market-data
feed, paper operation, or live trading.

## Decision

Approve the plan defaults:

- NSE CM ordinary shares in `EQ` only for this pilot. Keep the repository's base
  `EQ + SM` membership default unchanged.
- Use 20 prior exchange sessions plus decision session T, requiring a complete
  exact-identity valid OHLC, volume and turnover window.
- Require ordinary-share classification from an independently qualified,
  dated instrument-class source. `EQ`, an ISIN prefix, or a symbol heuristic
  is insufficient.
- Require mean turnover over the 20 sessions strictly before T of at least
  INR 100 million.
- Require adjusted close T strictly above the maximum adjusted high over the
  prior 20 sessions.
- Rank descending by adjusted close divided by prior range high minus one, then
  ascending by canonical identity. Retain at most 30 candidates and never pad.
- Use 20:00 Asia/Kolkata as the approved regular-session candidate cutoff.
  Special sessions require an explicitly versioned same-date cutoff before use.
- Treat incomplete essential observations as a blocked run, not an empty
  candidate list. Date-only inputs may produce diagnostics, not decisions.

## Evidence gate

Before a real-data scan, the snapshot must contain timely, exact-version
evidence for MII status, the Bhavcopy payload, instrument class and corporate
actions. A missing essential source, unresolved conflict, late/unproven version,
wrong series, or unresolved identity blocks the run.

## Alternatives rejected

- SM inclusion without its own classification and capacity audit.
- A weekday calendar or nearest-date identity/status fallback.
- A `close >` boundary accepted as `>=`.
- Substituting another provider, series, or a later revision when the cutoff
  version is missing.

## Enforcement

`swing scan`, `Snapshot`, `ScanPolicy`, strict Pydantic contracts and ST-02
tests enforce the policy. `BLOCKED_NO_ESTIMATE` remains the required outcome
until a qualified evidence bundle exists.
