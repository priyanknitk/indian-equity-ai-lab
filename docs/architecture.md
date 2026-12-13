# Architecture

The system's governing research principles, roadmap, and approval requirements
are defined in [Project charter](project-charter.md).

## Initial flow

Market data provider -> ingestion adapter -> raw immutable files -> validation and normalization -> Parquet datasets -> DuckDB/Polars analytics -> feature pipeline -> experiment/backtest engine.

## Design principles

1. Keep provider-specific code behind adapters.
2. Preserve raw source data separately from adjusted/derived data.
3. Attach retrieval timestamps, source identifiers, and schema versions to datasets.
4. Use exchange-local trading dates and explicit timezone handling.
5. Make feature calculations deterministic and testable.
6. Keep strategy decisions separate from risk controls and execution.
7. Do not add broker execution in the initial research milestone.


## Reference data and corporate actions

Corporate-action events and security identity mappings are separate reference
datasets with source provenance. Raw OHLCV is immutable. Normalized market rows
may retain row-level `series`, `isin`, and `exchange_instrument_id` metadata,
but these observations are not permanent mapping intervals. A dedicated
identity-observation model must remain separate from OHLCV and from explicit
symbol-transition records. Split/bonus adjustment factors are a derived layer;
dividends, rights issues, mergers and demergers require separately specified
methodologies before they can affect returns.

See [Security identity](security-identity.md) for the exact-date observation,
security-status snapshot, transition, and resolver contracts.

Point-in-time universe construction is a derived, policy-driven layer. It uses
exact-date status evidence and keeps market availability and tradability
separate from membership. See
[Point-in-time investable universe](point-in-time-universe.md).

The [systematic swing trading proposal](swing-trading-proposal.md) describes
an additive evidence and execution path without changing these contracts.
