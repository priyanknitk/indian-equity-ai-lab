# Indian Equity AI Lab

An open-source research platform for systematic trading, quantitative finance, and AI-assisted strategy discovery in Indian equity markets.

> **Research only.** This project is experimental software, not investment advice or a recommendation to buy or sell securities. Backtested results do not guarantee future performance.

## Current experiment

**EXP-001 — Momentum + Volume** investigates whether recent price momentum, combined with unusual trading volume, is associated with subsequent 5-session relative outperformance among NSE-listed equities.

The initial milestone is a reproducible daily market-data pipeline. No live trading or broker execution is included.

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
uv run python -m indian_equity_ai.cli --help
```

## Project status

Early-stage research scaffold. Data ingestion, data validation, feature engineering, and backtesting are being developed incrementally. Do not interpret placeholder modules or example configurations as validated trading strategies.

## Repository layout

```text
config/       Experiment and universe configuration
docs/         Architecture, data policy, methodology
experiments/  Reproducible experiment definitions
src/          Python package
tests/        Automated tests
```

## Data policy

Raw, processed, and derived market data are excluded from version control by default. Before redistributing any dataset, verify the provider's licensing and redistribution terms. This repository should contain code and metadata needed to obtain data, not unlicensed vendor data.

## Reproducibility

Every experiment should document:
- hypothesis and pre-registered evaluation criteria
- universe definition and constituent-history limitations
- data provider, retrieval date, and adjustment methodology
- feature definitions and availability timestamps
- execution assumptions, costs, and slippage
- chronological train/validation/test methodology
- code version and configuration used for results

## Disclaimer

This software is provided "as is", without warranty of any kind. It is for educational and research purposes only. Trading involves risk, including loss of capital. Users are responsible for complying with applicable laws, exchange rules, broker terms, and data-provider licenses.
