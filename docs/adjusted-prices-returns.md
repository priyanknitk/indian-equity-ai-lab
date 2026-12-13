# Adjusted prices and return series

## Scope

The adjusted-return MVP derives a separate research dataset from immutable raw
OHLCV. It currently supports TejHQ symbol datasets and applies only:

- stock splits,
- bonus issues.

Dividends, interest, rights, buybacks, mergers and demergers are recorded
elsewhere but are deliberately excluded from this price factor.

The output is not a total-return series.

## Method

For each split/bonus event, `shares_per_old_share` is the post-action share
count received for one pre-action share. Bars strictly before the ex-date are
multiplied by:

```text
1 / shares_per_old_share
```

Multiple events compound. Bars on and after the ex-date receive no factor for
that event. A caller may provide an `as_of_date`; events after that date are
excluded.

The resolver must first have identified the canonical action at its exact
date, symbol and series. The builder does not infer identity or infer actions
from price continuity.

The raw `open`, `high`, `low`, and `close` columns remain unchanged in the
derived frame and are copied alongside `adjusted_*` columns. Price continuity
is a derived convenience, not evidence that the event ratio is correct.

## Returns

Daily close returns are calculated from consecutive observed bars:

```text
raw_close_return = close[t] / close[t-1] - 1
adjusted_close_return = adjusted_close[t] / adjusted_close[t-1] - 1
```

The output retains `previous_bar_date` and
`calendar_days_from_previous_bar`. A missing trading row is not filled, and the
return is computed across the previous observed bar. Research code must choose
whether a larger calendar gap is acceptable for a given strategy.

## CLI

Build one symbol:

```bash
uv run ieal build-adjusted-returns \
  --symbol RELIANCE \
  --actions data/reference/corporate_actions.csv \
  --resolutions data/corporate_action_identity_audit/resolutions.csv \
  --data-dir data/raw \
  --provider tejhq \
  --series EQ \
  --output-dir data/derived/adjusted_returns
```

Omit `--symbol` to process every TejHQ symbol dataset. Existing derived files
are protected; pass `--overwrite` only when intentionally regenerating them.

Each output contains:

- original raw OHLCV and identity fields,
- `adjustment_factor`,
- adjusted OHLC,
- applied corporate-action event IDs,
- previous observed bar date/close,
- raw and adjusted close returns,
- calendar gap.

Each symbol also has a JSON manifest containing source and output hashes,
action IDs, as-of date, row counts, and methodology. A range-level
`summary.json` records input hashes and every output path.

## Limitations

- This phase does not calculate dividend-adjusted returns or total returns.
- It does not adjust volume. A separate current-share-equivalent volume method
  may be added later.
- It currently reads TejHQ symbol-partitioned EQ data. Support for
  date-partitioned all-series NSE data will be added only after explicit
  series-selection semantics are tested.
- A return across a multi-day observation gap remains a two-observation return;
  the gap is visible and should be treated as a strategy-specific data-quality
  issue.
