# Corporate actions and adjusted prices

## Data contract

Corporate actions are stored separately from raw daily bars. The canonical interchange file is `config/corporate_actions.example.csv`; copy it to a local data directory before adding records. Dates use ISO `YYYY-MM-DD`, amounts and ratios use decimal notation, and every row must retain its source. Do not commit downloaded exchange data or personal research datasets.

Required fields:

- `symbol` or `isin`: at least one stable identifier. Prefer ISIN when it has been verified against an exchange security master.
- `series`: optional exchange series such as `EQ` or `SM`; retained from the NSE export to disambiguate symbol-keyed events before ISIN enrichment.
- `action_type`: `split`, `bonus`, `dividend`, `interest`, `rights`, `buyback`, or `other`.
- `ex_date`: the date from which the security trades with the corporate action reflected in its price.
- `source`: where the event was obtained (for example, the NSE corporate-actions export).

Optional fields include announcement and record dates, `shares_per_old_share`, `cash_amount`, purpose, and source URL. For split and bonus events, `shares_per_old_share` is mandatory and means the number of post-action shares received for each pre-action share. For example, a 1:1 bonus is `2`; a 5-for-1 split is `5`. Do not encode a face-value ratio directly unless it has been converted into this share-count ratio.

## Source and acquisition

NSE publishes a Corporate Actions calendar with dividend, bonus, split, rights and other action categories and a CSV export: https://data.nseindia.com/corporate-actions. The page is the primary source of truth for this project. Its downloadable export should be retained locally with retrieval date and source URL; map its fields into the canonical interchange format without dropping the original purpose text. The current CSV import adapter and its supported columns are documented in [NSE corporate actions import](nse-corporate-actions-import.md). It consumes a user-downloaded export and does not rely on undocumented JSON endpoints.

NSE portal: https://www.nseindia.com/companies-listing/corporate-filings-actions

## Adjustment policy

Raw OHLCV remains immutable and unadjusted. `build_price_adjustment_factors` currently supports only split and bonus adjustments. For a bar before an ex-date, it multiplies OHLC by the inverse of the share-count ratio; events compound across time. Bars on or after the ex-date receive no factor for that event. By default, only events on or before the latest supplied trading date are applied; callers can provide an explicit `as_of_date` to make historical research reproducible. Volume adjustment is the inverse of the price factor if a research feature explicitly needs current-share-equivalent volume.

Dividends and interest payments are recorded separately but are not subtracted from historical prices by this function. Dividend-adjusted prices and total-return series require an explicit methodology (including special dividends, taxes, and reinvestment assumptions). Rights issues, demergers, mergers and buybacks also need action-specific valuation logic; they are intentionally not auto-adjusted. Never treat a simple split/bonus-adjusted close as a total-return series.

For the deterministic factor invariants and the separate empirical-review boundary, see [Corporate-action adjustment validation](corporate-action-validation.md).\n\n## Identity and survivorship

Symbols are exchange labels, not permanent security identifiers. Use ISIN as the preferred security identity and maintain symbol mappings with effective dates and source provenance. A daily Bhavcopy observation is evidence that a symbol/series/ISIN mapping was present on that date; it does not by itself establish the mapping's start or end date. Do not infer validity intervals from first/last observations without an explicit rule and review.

The current OHLCV full-universe history is not a point-in-time constituent universe. This corporate-action foundation does not solve delisted-security coverage or survivorship bias.
