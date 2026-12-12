# Data sources and licensing

## Provider decision for the first implementation

The first authenticated adapter targets **Upstox Historical Candle API V3**. Its official documentation describes daily candles available from January 2000, with a maximum one-decade retrieval window per request. Requests require an Upstox bearer access token and an instrument key:
- https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/

Instrument keys are resolved through Upstox's authenticated Instrument Search API, filtered to the exact NSE cash-equity segment and EQ instrument type:
- https://upstox.com/developer/api-documentation/instrument-search/

The adapter is isolated behind a provider-neutral interface. Zerodha Kite Connect is a viable alternative and documents archived daily candles across several years:
- https://kite.trade/docs/connect/v3/historical/

For institutional-grade source data and explicit licensing, evaluate NSE Data & Analytics' EOD/Historical Data products:
- https://www.nse.in/static/market-data/eod-historical-data-subscription
- https://www.nse.in/static/nse-data-and-analytics/data-information-vending

Do not assume broker API access grants redistribution rights. Before using a source beyond private research, verify current account entitlements, API terms, data usage rights, rate limits, corporate-action treatment, and redistribution restrictions.

## Canonical dataset

Daily rows use these columns:
- `date`: exchange-local trading date
- `symbol`: stable internal symbol
- `open`, `high`, `low`, `close`: numeric prices
- `volume`: traded quantity

The first adapter stores provider-returned OHLCV values as supplied. It does not claim that prices are adjusted for dividends or splits. Adjustment policy must be explicit before return calculations or backtests.

## Storage and provenance

Raw files are stored locally under `data/raw/provider=<provider>/interval=1d/`, one Parquet file per symbol. A sibling JSON manifest records the provider, requested range, row count, observed date range, retrieval timestamp, schema version, and SHA-256 checksum.

Raw market data is excluded from Git. Never commit credentials or datasets unless redistribution is explicitly permitted.

## Historical universe caveat

The initial symbol list is only a pipeline smoke-test sample. It is not a point-in-time universe. Long-horizon backtests require historical constituents, delisted securities, symbol changes, and corporate-action handling to avoid survivorship and look-ahead bias.
