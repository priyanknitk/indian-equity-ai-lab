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

Historical-mode Bhavcopy may use a retained official NSE CM archive without a
separate publication receipt only when the original archive is present, its
archive byte hash and normalized target hash match the ingestion sidecar, its
trading date and filename match, and its source URL is the official NSE CM
archive. The result is labeled `historical_archive_assumption`. This permits
practical historical diagnostics without proving the exact publication
instant. Prospective mode still requires actual capture before cutoff.

## Evidence gate

Before a real-data scan, the snapshot must contain exact-version MII status,
instrument class and corporate-action evidence. Bhavcopy must either be
capture/publication-qualified or satisfy the retained-official-archive rule
above. A missing essential source, unresolved conflict, wrong series, or
unresolved identity blocks the run.

## Alternatives rejected

- SM inclusion without its own classification and capacity audit.
- A weekday calendar or nearest-date identity/status fallback.
- A `close >` boundary accepted as `>=`.
- Substituting another provider or series.
- Substituting a later Bhavcopy revision without verified original source
  bytes and matching hashes.

## Enforcement

`swing scan`, `Snapshot`, `ScanPolicy`, strict Pydantic contracts and ST-02
tests enforce the policy. `BLOCKED_NO_ESTIMATE` remains the required outcome
until a qualified evidence bundle exists.
