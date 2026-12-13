# Security identity

## Separate concepts

Security identity data is intentionally split into four contracts:

1. **Canonical security identity:** a stable ISIN plus optional descriptive
   metadata. This is not a symbol-history model.
2. **Identity observation:** evidence that an exchange/segment/symbol/series/ISIN
   tuple existed on one observation date. It may retain the exchange instrument
   ID.
3. **Security-status observation:** an exact-date NSE CM MII snapshot containing
   listing, removal, readmission, normal-market status, eligibility, deletion,
   and security-type fields.
4. **Symbol transition:** an explicitly published old symbol, new symbol, and
   effective date.

These records are not inferred validity intervals. A first or last observation
does not prove the start or end of a mapping, and a missing Bhavcopy row is not
delisting evidence.

## Import workflows

Normalize an official NSE CM MII Security File downloaded from
<https://www.nseindia.com/all-reports>:

```bash
uv run ieal import-nse-security-master \
  --input NSE_CM_security_11122026.csv.gz \
  --date 2026-12-11 \
  --identity-output data/reference/identity_observations.csv \
  --status-output data/reference/security_status_observations.csv
```

NSE began daily website dissemination on 2024-02-05. The `--date` is explicit
because it is the provenance date of the snapshot, not a value inferred from
filesystem time.

Normalize NSE's published symbol-change history:

```bash
uv run ieal import-nse-symbol-changes \
  --input symbolchange.csv \
  --output data/reference/symbol_transitions.csv
```

Build exact-date observations from local market rows that contain identity
fields:

```bash
uv run ieal build-market-identity-observations \
  --provider nse_bhavcopy \
  --output data/reference/market_identity_observations.csv
```

Provider rows written before the identity-field milestone have no `series` or
`isin`. They are counted as skipped rather than assigned guessed values.

## Resolver policy

`resolve_identity`:

- Applies only explicit dated symbol transitions.
- Requires an identity observation for the exact date and series.
- Returns no ISIN when exact evidence is absent.
- Raises an error when exact observations conflict on ISIN.
- Does not forward-fill, backward-fill, or infer an effective interval.

Current securities lists are enrichment sources only. They are useful for names
and current ISINs, but are not historical as-of snapshots.
