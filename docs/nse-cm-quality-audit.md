# NSE CM all-series quality audit

Run the read-only quality audit after an all-series historical backfill:

```bash
uv run ieal audit-nse-cm-quality \
  --data-dir data/raw \
  --archive-dir data/source/nse_cm_bhavcopy \
  --output-dir data/nse_cm_quality_audit
```

The audit reads the normalized daily Parquet partitions under
`provider=nse_cm_all_series/interval=1d`, their sidecar manifests, and the
immutable source archives when present. It does not rewrite or repair any
input. It writes:

- `summary.json`: overall row, date, symbol, ISIN and series counts; validation
  status and source-generation counts; warning totals; integrity findings;
  and explicit policy flags.
- `series_coverage.csv`: row, symbol, ISIN, date and warning coverage by
  published NSE series.
- `warning_rows.csv`: source rows carrying one or more parser validation
  warnings.
- `warning_types.csv`: occurrence counts by exact warning text.
- `exact_date_identity_conflicts.csv`: same-date, same-symbol, same-series
  groups containing multiple non-null ISINs.
- `symbol_series_multiple_isins.csv`: descriptive list of symbol/series pairs
  associated with multiple ISINs over the full observed period.
- `integrity_issues.csv`: missing or invalid manifests, unreadable Parquet,
  schema omissions, row-count/date/hash mismatches, and missing or mismatched
  source archives.

## Interpretation

An exact-date `(date, symbol, series)` group with multiple ISINs is an identity
conflict requiring investigation. A symbol/series pair associated with
multiple ISINs across different dates is only a review candidate: it can
reflect a legitimate security identity transition and is not automatically a
conflict.

Series counts and first/last observation dates are descriptive coverage
statistics. They do not establish listing validity intervals. Missing dates or
missing Bhavcopy rows are not treated as delisting evidence. The audit does not
infer symbol transitions, relabel one series as another, or adjust OHLCV.

The source archive SHA-256 and normalized Parquet SHA-256 are checked against
the sidecar manifest when the corresponding files are available. This is an
integrity check against the recorded provenance, not an independent
verification of NSE's published values.
