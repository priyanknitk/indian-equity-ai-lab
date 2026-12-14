# Indian Equity AI Lab

An open-source research platform for systematic trading, quantitative finance, and AI-assisted strategy discovery in Indian equity markets.

> **Research only.** This project is experimental software, not investment advice or a recommendation to buy or sell securities. Backtested results do not guarantee future performance.

The project's governing vision, research principles, roadmap, decision process
and delivery rules are defined in [docs/project-charter.md](docs/project-charter.md).

The proposed [AI swing trader implementation plan](docs/ai-swing-trader-plan.md)
defines the daily workflow, agent work packages, and validation gates. It does
not authorize paper or live trading.

Split/bonus-adjusted prices and close-return derivation are documented in
[docs/adjusted-prices-returns.md](docs/adjusted-prices-returns.md).
The strict pre-portfolio EQ panel is documented in
[docs/research-inputs-eq-panel.md](docs/research-inputs-eq-panel.md).
The one-shot local-data verdict is documented in
[docs/research-integrity-gate.md](docs/research-integrity-gate.md).

## Current experiment

[**EXP-001 — Momentum + Volume**](experiments/exp_001_momentum_volume/README.md)
compares a five-session momentum-plus-volume portfolio with momentum-only and a
Nifty 50 ETF proxy, net of transaction costs.

## Data foundation

The data workflow uses:
- **TejHQ public Parquet dataset** for historical NSE EQ daily OHLCV backfills.
- **Official NSE CM-UDiFF Bhavcopy** for direct daily imports and ingestion consistency checks.

Both write to local Parquet with JSON provenance manifests. The older Upstox adapter remains available but is not required. TejHQ and NSE Bhavcopy share the same underlying exchange publication, so reconciliation validates ingestion consistency rather than providing independent market-price confirmation.

Normalized TejHQ and NSE rows retain source-provided `series` and `isin` when
available; NSE rows also retain the exchange `FinInstrmId` as
`exchange_instrument_id`. These are date-stamped row observations, not permanent
symbol mappings. Older local Parquet files remain valid and can be enriched by
re-ingestion.

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra dev
uv run pytest
uv run ieal status
```

After local reference and market data are present, validate the full research
pipeline and emit a fail-closed verdict:

```bash
uv run ieal verify-research-integrity
```

Backfill the full NSE EQ universe from TejHQ (recommended for research):

```bash
uv run ieal ingest-tejhq --all-symbols --start 2018-01-01 --end 2026-12-11
```

For a quick smoke test, omit `--all-symbols` to ingest only the symbols in `config/symbols.txt`.

Import a published NSE Bhavcopy for a specific trading date:

```bash
uv run ieal ingest-nse-bhavcopy --date 2026-12-11
```

Compare OHLCV for shared symbols and separately report universe coverage:

```bash
uv run ieal reconcile
```

The report is written to `data/reconciliation/summary.json` and `issues.parquet`. Missing bars for symbols present in both sources and actual OHLCV mismatches are reported as data-quality issues. Symbols present in only one provider are reported separately as coverage differences.

Data is stored under `data/raw/provider=<provider>/interval=1d/`. The `data/` directory is intentionally excluded from version control.

See [docs/data-sources.md](docs/data-sources.md) for source details, usage, data semantics, reconciliation, and licensing.
See [docs/security-identity.md](docs/security-identity.md) for NSE identity
observations, status snapshots, symbol transitions, and exact-date resolution.
See [docs/nse-all-series-ingestion.md](docs/nse-all-series-ingestion.md) for
historical official NSE CM ingestion across all published series.
See [docs/point-in-time-universe.md](docs/point-in-time-universe.md) for
after-close point-in-time membership, uncertainty, and series policy.
See
[docs/nse-cm-quality-audit.md](docs/nse-cm-quality-audit.md) for the read-only
coverage, warning, identity and provenance audit.
See
[docs/series-aware-corporate-action-audit.md](docs/series-aware-corporate-action-audit.md)
for ISIN/series-aware split and bonus price diagnostics and provider comparison.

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
- Identity fields are nullable when an upstream source or historical file does not expose them.
- Full-universe historical ingestion is not a point-in-time universe. Delisted securities and historical symbol/ISIN changes need separate survivorship-bias treatment.
- A starter-symbol ingestion is only a smoke-test sample, not a representative or point-in-time universe.
- TejHQ and NSE Bhavcopy share the same underlying exchange source; comparing them tests ingestion consistency, not independent price discovery.
- Data availability does not imply redistribution rights.
- This milestone does not implement live trading or broker order placement.

## Disclaimer

This software is provided "as is", without warranty of any kind. It is for educational and research purposes only. Trading involves risk, including loss of capital. Users are responsible for complying with applicable laws, exchange rules, broker terms, and data-provider licenses.
