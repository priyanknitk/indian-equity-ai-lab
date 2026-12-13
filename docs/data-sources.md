# Data sources and licensing

## Selected sources

### TejHQ historical dataset

The default historical backfill source is TejHQ's public Hugging Face dataset:
- Dataset: https://huggingface.co/datasets/tejhq/indian-markets
- Pipeline/source: https://github.com/tejhq/tej-bazaar
- Data documentation: https://tejhq.dev/docs
- Data terms: https://tejhq.dev/data-terms

The adapter downloads yearly NSE Parquet rollups and filters to the requested symbol, date range, and NSE EQ series. TejHQ documents NSE equity coverage from 2010-01-04. Its raw Bhavcopy tree contains unadjusted OHLCV; use the separate adjusted-price tree only after explicitly choosing an adjustment methodology.

### Direct NSE Bhavcopy

For independent daily verification and incremental updates, the project can download the official NSE CM-UDiFF Common Bhavcopy Final ZIP:
- NSE reports portal: https://www.nseindia.com/all-reports
- Current file pattern: `BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip`
- Direct archive host: `https://nsearchives.nseindia.com/content/cm/`

The direct downloader currently supports the CM-UDiFF schema from 2024-07-08 onward. Older dates should be backfilled from TejHQ. It imports NSE EQ series only and rejects malformed or invalid OHLCV rows.

### Other providers

The older Upstox adapter remains available as an optional provider. It is not required for the TejHQ/NSE workflow.

## Usage

Backfill the configured symbols from TejHQ:

```bash
uv run ieal ingest-tejhq --start 2018-01-01 --end 2026-12-12
```

Import a daily official NSE Bhavcopy (after the exchange has published it):

```bash
uv run ieal ingest-nse-bhavcopy --date 2026-12-11
```

For a multi-session comparison, import a date range (weekends are skipped and missing Bhavcopy files are treated as holidays/not-yet-published):

```bash
uv run ieal ingest-nse-range --start 2026-12-01 --end 2026-12-11
```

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

By default, reconciliation compares only the intersection of the providers' available date ranges. This matters because TejHQ contains the historical archive while direct NSE Bhavcopy imports are incremental. Use `--start` and `--end` to choose a specific comparison window:

```bash
uv run ieal reconcile --start 2026-12-01 --end 2026-12-11
```

The command:
- Full-outer-joins on `date, symbol`, so missing bars are visible on either side.
- Reports `missing_left`, `missing_right`, and `value_mismatch` rows.
- Compares OHLC prices with configurable absolute/relative tolerances and volume exactly.
- Reports row/symbol counts, each source's latest date, age in calendar days, and a configurable stale threshold (default four days).
- Writes `data/reconciliation/summary.json` and `data/reconciliation/issues.parquet`.

A missing row can reflect series membership, suspension, a source gap, or a different universe; investigate before treating it as a bad record. The freshness threshold is calendar-day based, so adjust it around long exchange holidays. This comparison checks the two ingestion paths, not independent data sources: TejHQ is also derived from exchange Bhavcopy.
