# Data sources and licensing

## Selected sources

### TejHQ historical dataset

The default historical backfill source is TejHQ's public Hugging Face dataset:
- Dataset: https://huggingface.co/datasets/tejhq/indian-markets
- Pipeline/source: https://github.com/tejhq/tej-bazaar
- Data documentation: https://tejhq.dev/docs
- Data terms: https://tejhq.dev/data-terms

The adapter downloads yearly NSE Parquet rollups and filters the requested date range and NSE EQ series. It supports two ingestion modes:
- Starter-symbol mode reads only the symbols in `config/symbols.txt`.
- Full-universe mode reads all symbols with EQ-series rows in the selected date range in one Polars scan per annual file, then writes one local Parquet dataset per symbol.

TejHQ documents NSE equity coverage from 2010-01-04. Its raw Bhavcopy tree contains unadjusted OHLCV; use the separate adjusted-price tree only after explicitly choosing an adjustment methodology. Full-universe ingestion is the intended research default; it is not a point-in-time constituent universe. Delisted securities and historical symbol/ISIN changes need separate survivorship-bias treatment before strategy conclusions.

### Direct NSE Bhavcopy

For daily verification and incremental updates, the project can download the official NSE CM-UDiFF Common Bhavcopy Final ZIP:
- NSE reports portal: https://www.nseindia.com/all-reports
- Current file pattern: `BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip`
- Direct archive host: `https://nsearchives.nseindia.com/content/cm/`

The direct downloader currently supports the CM-UDiFF schema from 2024-07-08 onward. Older dates should be backfilled from TejHQ. It imports NSE EQ series only and rejects malformed or invalid OHLCV rows.

## Historical NSE CM all-series source

The separate `nse_cm_all_series` provider preserves every series published in
official legacy and CM-UDiFF Bhavcopy archives. It stores immutable source
archives and normalized date-partitioned Parquet without changing the TejHQ or
existing `nse_bhavcopy` datasets. See
[Historical NSE CM all-series ingestion](nse-all-series-ingestion.md) for the
schema matrix, storage layout and commands.

## Market-row identity fields

Normalized daily market rows always contain the required OHLCV columns
`date, symbol, open, high, low, close, volume`. Adapters retain these nullable
identity fields when available:

| Field | NSE CM-UDiFF | TejHQ | Older local files |
|---|---|---|---|
| `series` | EQ (`SctySrs`) | Source series, filtered to EQ | Absent |
| `isin` | `ISIN`; blank values remain null | Source ISIN when present; blank/absent values remain null | Absent |
| `exchange_instrument_id` | NSE `FinInstrmId` stored as text | Null; not exposed in TejHQ's annual schema | Absent |

The direct NSE source is restricted to the CM-UDiFF format available from
2024-07-08. The legacy NSE Bhavcopy archive did not contain ISIN on a sampled
2011-01-03 file and did contain it on 2011-10-03; field presence must be checked
rather than assumed for older histories.

These are row-level source identity values, not permanent mapping intervals.
Missing observations do not prove a symbol or ISIN transition, and the fields do
not by themselves establish listing, delisting, or mapping validity dates.

Existing Parquet datasets remain valid OHLCV inputs. Files written by the
current version use manifest schema version 2 and may contain the three nullable
identity columns. Re-ingesting a date adds available identity values through a
schema-relaxed upsert; it does not rewrite unrelated dates or infer missing
values. Reconciliation intentionally continues to compare OHLCV and coverage,
not identity mappings.

### Other providers

The older Upstox adapter remains available as an optional provider. It currently
returns the base OHLCV schema and is not required for the TejHQ/NSE workflow.

## Usage

Backfill the full NSE EQ universe from TejHQ (recommended for research):

```bash
uv run ieal ingest-tejhq --all-symbols --start 2018-01-01 --end 2026-12-11
```

The command downloads each annual Parquet file once, scans it for the requested date range and EQ series, and writes one local dataset per symbol. It does not fetch the data separately for each symbol.

For a quick smoke test, backfill only the configured starter symbols:

```bash
uv run ieal ingest-tejhq --start 2018-01-01 --end 2026-12-11
```

Import a published NSE Bhavcopy for a specific trading date (after the exchange has published it):

```bash
uv run ieal ingest-nse-bhavcopy --date 2026-12-11
```

For a multi-session comparison, import a date range:

```bash
uv run ieal ingest-nse-range --start 2026-11-01 --end 2026-12-11
```

The range importer checks weekdays and explicitly configured exceptional weekend sessions. Weekday holidays and dates without a published Bhavcopy are treated as no-file dates. Exceptional weekend sessions must be added to `src/indian_equity_ai/ingestion/nse_calendar.py` from NSE's published trading calendar. The calendar deliberately does not assume that every weekend is closed.

TejHQ files are stored under `data/raw/provider=tejhq/interval=1d/`; direct exchange files are stored under `data/raw/provider=nse_bhavcopy/interval=1d/`. The same canonical OHLCV schema and JSON provenance manifests are used for both.

## Data quality and reconciliation

- TejHQ's public dataset is itself built from official NSE/BSE Bhavcopy files. The direct NSE feed is therefore an independent retrieval/ingestion check, not an independent market-data origin.
- Reconcile overlapping dates on `date, symbol`; compare OHLCV values and record any differences rather than silently overwriting one source with another.
- The initial direct downloader handles CM-UDiFF files only; legacy NSE formats are intentionally not parsed by this adapter.
- Raw Bhavcopy prices are unadjusted. Corporate actions (splits, bonuses, dividends, symbol/ISIN changes) must be handled before computing long-horizon returns.
- Missing rows may indicate a holiday, a suspended security, a series change, or a source gap; do not automatically forward-fill prices.

## Licensing and permitted use

TejHQ states that personal research, backtesting, paper trading, local storage, and private dashboards are free. Its terms prohibit publishing or reselling raw data and require a Pro plan for use in a product, for clients, or inside a business. TejHQ also states it does not hold an NSE/BSE data licence; exchange terms apply independently. Review the current terms before any redistribution or commercial use:
- https://tejhq.dev/data-terms
- https://www.nseindia.com/

The TejHQ pipeline code is MIT-licensed, but that licence does not apply to the underlying exchange data. Never commit credentials or downloaded market datasets to Git.

## Cross-source reconciliation

After importing both providers for overlapping dates, run:

```bash
uv run ieal reconcile
```

By default, reconciliation compares only the intersection of the providers' available date ranges. Use `--start` and `--end` to choose a specific comparison window:

```bash
uv run ieal reconcile --start 2026-12-01 --end 2026-12-11
```

The command deliberately separates two questions:

1. **Universe coverage:** How many symbols and rows exist in each provider, and how many symbols occur only on one side?
2. **Data consistency:** For symbols present in both providers during the comparison window, do daily OHLCV values agree?

The OHLCV full-outer-join is restricted to shared symbols. This prevents a broad NSE Bhavcopy import from producing tens of thousands of misleading `missing_left` records merely because TejHQ was previously ingested for only ten starter symbols. Missing dates for a shared symbol are still reported as `missing_left` or `missing_right`; actual price/volume differences are `value_mismatch`.

The report includes:
- Symbol and row coverage for each provider, shared-symbol count, and provider-exclusive symbol/row counts.
- OHLCV comparison row counts and `missing_left`, `missing_right`, and `value_mismatch` counts for shared symbols only.
- Each source's latest date, age in calendar days, and a configurable stale threshold (default four days).

The command writes `data/reconciliation/summary.json` (schema version 2) and `data/reconciliation/issues.parquet`. If there are no shared symbols in the selected window, reconciliation stops with a clear error rather than reporting an empty comparison as a pass.

A missing bar can reflect a holiday, suspension, source gap, or series change; investigate before treating it as a bad record. The freshness threshold is calendar-day based, so adjust it around long exchange holidays. This comparison checks the two ingestion paths, not independent data sources: TejHQ is also derived from exchange Bhavcopy.


## Corporate actions and security identity

See [Corporate actions and adjusted prices](corporate-actions.md) for the normalized event contract, NSE source, and explicit adjustment policy. Raw OHLCV remains unchanged; split/bonus-adjusted prices are derived separately. Symbol-to-ISIN mappings must be date-aware and source-backed; do not infer effective intervals from first/last observations.
