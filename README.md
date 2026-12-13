# Indian Equity AI Lab

An open-source research platform for systematic trading, quantitative finance, and AI-assisted strategy discovery in Indian equity markets.

> **Research only.** This project is experimental software, not investment advice or a recommendation to buy or sell securities. Backtested results do not guarantee future performance.

## Current experiment

**EXP-001 — Momentum + Volume** investigates whether recent price momentum, combined with unusual trading volume, is associated with subsequent 5-session relative outperformance among NSE-listed equities.

## Data foundation

The initial data workflow uses two sources:
- **TejHQ public Parquet dataset** for historical NSE EQ daily OHLCV backfills.
- **Official NSE CM-UDiFF Bhavcopy** for direct daily imports and source verification.

Both write to local Parquet with JSON provenance manifests. The older Upstox adapter remains available but is not required.

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra dev
uv run pytest
uv run ieal status
```

Backfill the starter symbols from TejHQ:

```bash
uv run ieal ingest-tejhq --start 2018-01-01 --end 2026-12-12
```

Import a published NSE Bhavcopy for a specific trading date:

```bash
uv run ieal ingest-nse-bhavcopy --date 2026-12-11
```

Compare overlapping source dates, find missing bars and OHLCV differences, and check data freshness:

```bash
uv run ieal reconcile
```

The report is written to `data/reconciliation/summary.json` and `issues.parquet`. Use `--start` and `--end` to narrow the comparison window.

Data is stored under `data/raw/provider=<provider>/interval=1d/`. The `data/` directory is intentionally excluded from version control.

See [docs/data-sources.md](docs/data-sources.md) for source details, usage, data semantics, reconciliation, and licensing.

## Repository layout

```text
config/       Experiment and instrument configuration
docs/         Architecture, data policy, methodology
experiments/  Reproducible experiment definitions
src/          Python package and ingestion pipeline
tests/        Automated tests
```

## Important limitations

- Raw OHLCV is unadjusted; corporate actions must be accounted for before long-horizon return calculations.
- The starter universe is only a smoke-test sample, not a point-in-time universe.
- TejHQ and NSE Bhavcopy share the same underlying exchange source; comparing them tests ingestion consistency, not independent price discovery.
- Data availability does not imply redistribution rights.
- This milestone does not implement live trading or broker order placement.

## Disclaimer

This software is provided "as is", without warranty of any kind. It is for educational and research purposes only. Trading involves risk, including loss of capital. Users are responsible for complying with applicable laws, exchange rules, broker terms, and data-provider licenses.
