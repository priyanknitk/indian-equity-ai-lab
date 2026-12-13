# Historical NSE CM all-series ingestion

## Scope

`nse_cm_all_series` is a separate provider for official NSE cash-market
Bhavcopy data. It does not modify TejHQ, the existing `nse_bhavcopy` EQ
verification feed, or their existing Parquet datasets.

The provider retains every row and every series published in the CM Bhavcopy.
It does not define an ordinary-equity universe. Series selection belongs in
queries and derived datasets.

## Source generations

| Generation | Canonical dates | Identity | Notes |
|---|---|---|---|
| `legacy_v1` | Legacy archives without `ISIN`/`TOTALTRADES` | `SYMBOL`, `SERIES` | Date from `TIMESTAMP`; no exchange instrument ID |
| `legacy_v2` | Legacy archives containing `ISIN`/`TOTALTRADES` | Adds `ISIN` | Header-driven; exact introduction date is not hard-coded |
| `udiff_v1` | Canonical from 2024-07-08 | `TckrSymb`, `SctySrs`, `ISIN`, `FinInstrmId` | Also retains business date and `SsnId` |

The parser selects generation from headers. The date router uses legacy files
through 2024-07-05 and UDiFF from 2024-07-08. UDiFF overlap archives during
early 2024 remain a separate source artifact until an explicit comparison
requires them; they are not loaded twice into normalized data.

Official references:

- [NSE All Reports](https://www.nseindia.com/all-reports)
- [NSE UDiFF Bhavcopy schema](https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Proposed%20UDiFF%20Bhavcopy%20file%20formats.xlsx)
- [NSE series legend](https://www.nseindia.com/static/market-data/legend-of-series)

## Storage

Original archives are immutable:

```text
data/source/nse_cm_bhavcopy/
  year=2024/month=07/day=08/
    BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip
    BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip.manifest.json
```

Normalized output is partitioned by trading date, not symbol:

```text
data/raw/provider=nse_cm_all_series/interval=1d/
  year=2024/
    date=2024-07-08.parquet
    date=2024-07-08.manifest.json
```

One file contains all source series for one canonical exchange date. Queries
must use symbol and series together. `EQ`, `BE`, `SM`, `ST`, `T0`, `BL` and
other codes are not merged.

Normalized rows include OHLCV plus date/business date, exchange, segment,
symbol, series, ISIN, exchange instrument ID, instrument type/name, session
ID, source generation, archive SHA-256, source row number/hash, parser
version, and row validation status/warnings. Legacy-only null fields are not
backfilled. A blank published `LAST`/`LastPric` is valid nullable evidence; a
non-empty value that cannot be parsed as a number still produces
`invalid last`.

## Integrity and idempotency

An existing archive with a different byte hash is a conflict and fails rather
than being overwritten. A normalized daily file is reused when its archive
SHA-256 and parser version match.

Exact duplicate normalized rows are emitted once, retaining the lowest source
row number and recording the duplicate count. Rows with a conflicting logical
key are preserved with `validation_status=conflict` by default. The logical
key is:

```text
date, exchange, segment, symbol, series, session_id
```

`--strict` rejects logical conflicts and rows whose parsed date differs from
the requested trading date. The raw archive remains available for forensic
review.

## CLI

Ingest one official archive:

```bash
uv run ieal ingest-nse-cm --date 2026-12-11
```

Ingest a local archive:

```bash
uv run ieal ingest-nse-cm \
  --date 2026-12-11 \
  --input /path/to/BhavCopy_NSE_CM_0_0_0_20261211_F_0000.csv.zip \
  --dry-run
```

Backfill a range:

```bash
uv run ieal ingest-nse-cm-range \
  --start 2018-01-01 \
  --end 2026-12-11 \
  --scan-all-dates \
  --summary data/nse_cm_ingestion/summary.json
```

`--scan-all-dates` checks weekends as well as weekdays, which is required for
a complete historical discovery pass. Without it, the existing NSE candidate
calendar is used and exceptional historical weekend sessions may be absent.

`--schema auto` detects the source from its header. Supported forced values are
`legacy-v1`, `legacy-v2`, `legacy-auto`, and `udiff-v1`.

There is intentionally no `--series` ingest option. Raw ingestion always
retains all published series. Series filtering is a consumer concern.

## Corporate-action audit integration

This PR provides source data only. A later series-aware audit can:

1. Search exact `(date, symbol, action series, ISIN)`.
2. Report same-ISIN rows on other exchange series as candidates.
3. Preserve `BE`/`ST`/`SM` differences instead of relabelling them as `EQ`.
4. Use explicit policy before selecting an alternative-series pre/ex-date bar.
5. Compound same-date split and bonus events.

No market absence is converted into a validity interval, delisting inference,
or identity change.

## Limitations

- Sampled legacy archives are available from 1995 onward, but this does not
  prove complete daily coverage or an SLA.
- Legacy v1 has no ISIN or exchange instrument ID.
- `EQ` alone does not distinguish ordinary shares from ETFs.
- NSE series meanings and trading mechanisms evolve.
- Legacy/UdiFF overlap rows are available in early 2024 but are not
  double-loaded into normalized daily output.
- The parser retains source-observed values and validation warnings; it does
  not repair exchange rows.
