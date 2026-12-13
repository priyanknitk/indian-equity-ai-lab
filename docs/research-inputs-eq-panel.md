# EQ research inputs preflight

## Purpose

This MVP produces reproducible market and identity inputs for research. It is
not a signal, portfolio, transaction, or return simulator. It reads only
`provider=nse_cm_all_series`, interval `1d`, and series `EQ`.

Each output row is one exact `(date, ISIN, series)` identity. Its `date` is the
next locally observed session after an after-close decision date. Membership is
joined only from exact-date NSE CM MII evidence. The provider's symbol and
exchange instrument ID must also match the exact point-in-time identity; they
are retained as evidence and are never used to bridge a different ISIN or
series.

Build the panel:

```bash
uv run ieal build-research-inputs-eq-panel \
  --start 2026-12-10 \
  --end 2026-12-11 \
  --status-observations data/reference/nse_mii_security_status_observations.csv \
  --actions data/reference/corporate_actions.csv \
  --resolutions data/corporate_action_identity_audit/resolutions.csv \
  --data-dir data/raw \
  --output-dir data/research_inputs/eq_panel
```

For a hard coverage gate over an independently known session calendar, provide
`--expected-sessions sessions.txt` (one ISO date per line) or a CSV with a
`date` column. The builder fails on:

- a listed date partition missing from the requested range,
- a requested decision date without exact MII evidence,
- ambiguous duplicate `(date, ISIN, series)` raw rows,
- a raw row in the wrong date partition,
- a missing or SHA-mismatched raw Parquet manifest,
- a final decision date without a next local observed session.

Dates not present in an explicit session list are not inferred from weekdays
or holidays.

## Corporate actions

Only resolved split and bonus actions are applied. The canonical action and
resolution must retain the same event ID, original symbol and exact `EQ`
series. NSE action exports commonly omit ISIN, so the resolution's exact ex-date
ISIN is canonical evidence; a nonblank action ISIN, when present, must match
it. The resolution must also supply exactly one event exchange instrument ID.

At the action ex-date, one exact market row must confirm the resolved symbol,
series, ISIN and instrument ID. Factors can then reach predecessor bars only
when their exact series and instrument ID match that validated event identity.
This preserves explicit KMEW-style continuity across an ISIN change without
using a symbol-only, nearest-date, or inferred bridge. Unresolved, conflicting,
non-EQ, unconfirmed, and missing-identity actions are counted and excluded. No
symbol, ISIN or series is silently bridged.

Adjusted OHLC reuses `build_price_adjustment_factors` and applies backward
split/bonus factors. Raw OHLC is copied unchanged, all four adjusted values are
checked against the factor, and action IDs are retained on affected rows.
Dividends and every other action type remain outside this MVP.

## Outputs and reproducibility

`eq_research_panel.parquet` is sorted deterministically by date, ISIN and
series. `point_in_time_universe/` preserves exact-date membership evidence and
SHA-256 hashes for each decision snapshot.
`summary.json` records:

- raw Parquet and manifest paths and SHA-256 hashes,
- input action/status/resolution hashes,
- requested and required partition dates,
- membership, excluded, unresolved and conflict counts,
- action IDs applied and excluded,
- adjustment recomputation validation,
- the exact provider, identity, timing and adjustment policies.

Raw files are read-only. Existing output requires `--overwrite`.
