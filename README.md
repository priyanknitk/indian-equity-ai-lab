# Indian Equity AI Lab

An open-source research platform for systematic trading, quantitative finance, and AI-assisted strategy discovery in Indian equity markets.

> **Research only.** This project is experimental software, not investment advice or a recommendation to buy or sell securities. Backtested results do not guarantee future performance.

## Current experiment

**EXP-001 — Momentum + Volume** investigates whether recent price momentum, combined with unusual trading volume, is associated with subsequent 5-session relative outperformance among NSE-listed equities.

## Data foundation status

The first ingestion milestone includes:
- Provider-neutral historical data contract.
- Upstox Historical Candle API V3 adapter for daily OHLCV.
- OHLCV validation and duplicate detection.
- Local Parquet persistence with atomic file replacement.
- JSON provenance manifests and SHA-256 checksums.
- Automated tests and GitHub Actions CI.

The Upstox adapter requires an access token and an instrument-key mapping. No credentials or market data are stored in Git.

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra dev
uv run pytest
uv run ieal status
```

Configure your Upstox credentials and instrument mapping:

```bash
export UPSTOX_ACCESS_TOKEN="your-access-token"
cp config/instruments.example.csv config/instruments.csv
# Fill symbol,instrument_key using the current Upstox instrument master.
```

Fetch a daily range:

```bash
uv run ieal ingest --start 2020-01-01 --end 2026-12-12
```

Files are written under `data/raw/provider=upstox/interval=1d/`. The `data/` directory is intentionally excluded from version control.

## Repository layout

```text
config/       Experiment and instrument configuration
docs/         Architecture, data policy, methodology
experiments/  Reproducible experiment definitions
src/          Python package and ingestion pipeline
tests/        Automated tests
```

## Important limitations

- The adapter stores OHLCV as returned by the provider; adjusted-price semantics must be verified before return calculations.
- The starter universe is not point-in-time and is unsuitable for unbiased long-horizon backtests.
- Data availability does not imply redistribution rights.
- This milestone does not implement live trading or broker order placement.

## Disclaimer

This software is provided "as is", without warranty of any kind. It is for educational and research purposes only. Trading involves risk, including loss of capital. Users are responsible for complying with applicable laws, exchange rules, broker terms, and data-provider licenses.
