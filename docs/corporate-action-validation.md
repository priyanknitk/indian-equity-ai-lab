# Corporate-action adjustment validation

## Purpose

This document defines the validation boundary for the derived split/bonus-adjusted
price view. It does not change canonical corporate-action records or raw OHLCV.

## Automated factor invariants

The unit suite validates these deterministic properties of
`build_price_adjustment_factors`:

1. **Backward-only adjustment:** an event affects bars strictly before its
   ex-date. The ex-date bar and later bars retain a factor of one for that event.
2. **Share-count arithmetic:** each split or bonus contributes the inverse of
   its post-action shares-per-old-share ratio.
3. **Compounding:** multiple eligible events multiply; events on the same
   ex-date also compound.
4. **Point-in-time cutoff:** only split/bonus events with
   `ex_date <= as_of_date` are eligible. The cutoff is inclusive.
5. **Determinism:** event ordering does not change factors, and trading-date
   ordering does not change the date-to-factor mapping.
6. **Non-price actions:** dividends, interest, rights, buybacks and other
   actions do not silently alter price factors.
7. **Empty and duplicate dates:** empty input produces no factors; repeated
   trading dates produce one mapping entry.

Run the deterministic checks with:

```bash
uv run pytest tests/test_corporate_actions.py
uv run ruff check src tests
```

## Applying factors safely

The factor function returns a date-to-`Decimal` mapping. A consumer must apply
that mapping only to a derived price view, never overwrite source Parquet or raw
OHLCV. For each bar, the same factor is applied to open, high, low and close.
Volume is not changed by the price-factor function; any current-share-equivalent
volume series must be an explicitly separate derived field and use the inverse
price factor.

The caller must scope the supplied actions to the security being adjusted.
The factor builder accepts an iterable of events and does not itself partition
events by symbol or ISIN.

## Empirical audit command

Run the event-level diagnostic against the stored raw daily bars and the exact-date
identity resolver output:

```bash
uv run ieal audit-corporate-action-adjustments \
  --actions data/reference/corporate_actions.csv \
  --resolutions data/corporate_action_identity_audit/resolutions.csv \
  --data-dir data/raw \
  --provider tejhq \
  --output-dir data/corporate_action_adjustment_audit
```

The command writes `corporate_action_adjustment_audit.csv` and `summary.json`.
For each split/bonus event it reports the previous available bar, ex-date OHLCV,
expected post/pre price scale (`1 / shares_per_old_share`), observed ex-date
open/close relative to the previous close, and percentage deviation from the
expected scale. It uses the resolved symbol to locate the corresponding stored
Parquet dataset.

Statuses distinguish unresolved identity, missing symbol datasets, missing
previous bars, missing ex-date bars, and events with both required bars.
A missing bar is reported as a data condition; it is not treated as delisting
or as proof that an event is invalid. The command never writes to Parquet or
changes canonical action/resolution records. No pass/fail deviation threshold
is applied because price movement and market microstructure make continuity
a diagnostic rather than a correctness assertion.

## What these tests do not prove

Passing unit tests proves arithmetic and cutoff semantics, not that NSE event
ratios are correct, that every event has been captured, or that adjusted prices
match an independently published adjusted-price series.

Empirical review is a separate, data-dependent step. For each resolved split
and bonus action, inspect the security's raw bars around the ex-date and compare
the pre/post price scale with the stated share-count ratio. Treat this as a
diagnostic, not an assertion: market movement, price limits, suspensions,
illiquidity, and other simultaneous events can create legitimate deviations.
Review source purpose and ratio against the original NSE corporate-action
record. Do not auto-correct event ratios from observed prices.

## Explicitly out of scope

- Dividend-adjusted prices and total-return calculations.
- Rights, mergers, demergers, buybacks, and other event-specific valuation.
- Automatic inference of missing corporate actions.
- Treating price continuity as proof of identity or event correctness.
- Modifying raw OHLCV or canonical event records during validation.
