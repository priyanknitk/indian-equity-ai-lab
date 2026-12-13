# Series-aware corporate-action adjustment audit

The original `audit-corporate-action-adjustments` command reads symbol-partitioned
provider datasets such as TejHQ. The NSE all-series provider is date-partitioned
and must be queried by identity, not by a symbol filename.

## Run a provider comparison

After the NSE all-series backfill and corporate-action identity resolution:

```bash
uv run ieal compare-corporate-action-adjustments \
  --actions data/reference/corporate_actions.csv \
  --resolutions data/corporate_action_identity_audit/resolutions.csv \
  --data-dir data/raw \
  --baseline-provider tejhq \
  --candidate-provider nse_cm_all_series \
  --output-dir data/corporate_action_adjustment_comparison
```

The command runs both providers against the same corporate-action records and
the same identity-resolution output. It writes separate provider-specific
audits under the output directory, plus:

- `provider_comparison.csv`: event-level baseline/candidate statuses,
  identity-match method, previous-bar dates and diagnostic close-ratio
  deviations.
- `comparison_summary.json`: status counts, status transitions and events
  newly eligible for review.

## NSE all-series identity rules

For `nse_cm_all_series`:

1. Primary matching uses `ISIN + series`. The symbol may differ across dates
   when an explicit identity transition is represented by the stable ISIN.
2. Legacy rows without ISIN may be used only with exact `symbol + series`
   matching. The output labels this as a legacy fallback.
3. A legacy fallback is blocked if a different non-null ISIN is observed for
   the same symbol/series in the candidate market data.
4. If the action resolution has no ISIN and the symbol/series maps to multiple
   ISINs across the observed market data, the event is marked
   `ambiguous_market_identity`.
5. No symbol-only or cross-series fallback is allowed. Multiple candidate
   rows on one date are marked `ambiguous_market_rows`; the audit does not
   choose one arbitrarily.

Possible all-series statuses include `missing_series_dataset`,
`ambiguous_market_identity`, and `ambiguous_market_rows`, in addition to
the existing unresolved/missing-bar/ready statuses.

## Interpretation and limitations

- The latest identity-matched bar strictly before the ex-date is compared with
  the ex-date bar.
- Expected post/pre price scale is `1 / shares_per_old_share`.
- Open/close ratios and deviations are diagnostics, not pass/fail tests.
- The baseline and candidate provider prices are never mixed.
- Raw Parquet, source archives, corporate-action records and identity
  resolutions are read-only inputs.
- Legacy rows without ISIN remain lower-confidence identity matches even when
  symbol/series matching is unambiguous.
- The comparison measures coverage and status changes; it does not establish
  that a corporate-action event or price series is economically correct.


## Event-scoped predecessor identity

The ex-date identity resolution remains authoritative for the corporate-action
event. The audit evaluates the two market-data legs separately:

1. The ex-date row must match the resolved symbol, exact series and resolved
   ISIN.
2. A predecessor row with the same ISIN and series is eligible as before.
3. A predecessor row with a different ISIN is eligible only when the
   resolution for this specific event contains exactly one exchange instrument
   ID, the exact ex-date Bhavcopy row confirms that ID, and the predecessor
   Bhavcopy row has the same ID and series.
4. A matching symbol, instrument name, nearby identity observation or
   cross-series row is not sufficient evidence. If the event-scoped instrument
   ID cannot be confirmed on both market rows, the different-ISIN predecessor
   is not accepted.

The audit reports `previous_bar_identity_match` separately from the overall
market identity method. It also populates exact ex-date OHLCV and identity
fields before evaluating predecessor availability, so a missing predecessor
does not erase evidence that the ex-date row exists.

This rule uses the instrument ID already retained in the exact-date identity
resolution; it does not alter canonical corporate actions or identity
resolution, infer validity intervals, or use nearest-date matching.
