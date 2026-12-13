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
  --identity-output data/reference/nse_mii_identity_observations.csv \
  --status-output data/reference/nse_mii_security_status_observations.csv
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


## Corporate-action identity resolution

Corporate actions are resolved against date-stamped identity observations, not
against the presence of an OHLCV bar. This is important for securities that
have an identity on an ex-date but did not trade that day.

Build market-derived identity observations and import the relevant NSE MII
snapshots and symbol transitions first. Then run:

```bash
uv run ieal resolve-corporate-action-identities \
  --actions data/reference/corporate_actions.csv \
  --identities data/reference/identity_observations.csv \
  --market-identities data/reference/market_identity_observations.csv \
  --transitions data/reference/symbol_transitions.csv \
  --output-dir data/corporate_action_identity_audit
```

Repeat `--identities` for multiple dated MII snapshot files. The market-derived
identity file is optional and is included when present.

The command writes:

- `resolutions.csv`: one row per action, including status, reason, resolved
  symbol, ISIN, evidence sources, source URLs, and exchange instrument IDs.
- `summary.json`: totals and coverage grouped by resolution status, series,
  ex-date, and evidence source.

Resolution statuses distinguish exact market observations, exact identity
observations, explicit symbol transitions, missing series, missing exact-date
evidence, ISIN mismatches, and conflicts. Non-EQ actions without an exact
identity observation are reported separately as outside the stored EQ market
history; this does not assert that the security was invalid or unlisted.

The resolver requires an action series. It uses NSE CM identity observations
for exact exchange/segment/symbol/series/date matching, and applies only
explicit symbol transitions published by NSE. An action ISIN, when present,
must agree with the exact-date observation. It never uses a nearest-date
observation, forward/backward fill, an inferred validity interval, or an
OHLCV row as a prerequisite.


## Corporate-action identity gap audit

After running the corporate-action identity resolver, generate a diagnostic
report for unresolved actions:

```bash
uv run ieal audit-corporate-action-identity-gaps \
  --resolutions data/corporate_action_identity_audit/resolutions.csv \
  --identities data/reference/identity_observations.csv \
  --market-identities data/reference/market_identity_observations.csv \
  --output-dir data/corporate_action_identity_audit/gap_audit
```

Repeat `--identities` for each dated MII snapshot available. The identity
snapshot inputs and market-derived observations are kept separate in the
diagnostics. The market-observation input is optional; if the default path is
absent, the audit still reports the supplied MII coverage.

The command writes:

- `gap_details.csv`: one row per unresolved action, with series, action type,
  ex-date, resolution status, and the nearest previous/next same-symbol,
  same-series observation dates in each supplied evidence set.
- `summary.json`: unresolved counts grouped by status, series, action type,
  year, diagnostic category, and the top unresolved symbols; it also records
  the observation-date coverage supplied to the audit.

Neighboring observations and their calendar-day distances are diagnostic
context only. They do not prove that a symbol/series/ISIN mapping was valid on
the ex-date and are never used to change a resolution. The audit does not
infer validity intervals, fill missing dates, or silently resolve actions.


## Historical NSE MII snapshot batch import

The single-snapshot importer remains available. For historical backfills, create
a manifest that explicitly maps each local NSE CM MII export to its observation
date. Do not infer the snapshot date from the filename or filesystem timestamp.

Example `data/reference/nse_mii_manifest.csv`:

```csv
file_path,observation_date,source_url
downloads/NSE_CM_MII_05022024.csv.gz,2024-02-05,https://www.nseindia.com/all-reports
downloads/NSE_CM_MII_06022024.csv.gz,2024-02-06,https://www.nseindia.com/all-reports
downloads/NSE_CM_MII_07022024.csv.gz,2024-02-07,https://www.nseindia.com/all-reports
```

Paths are relative to the manifest file. `source_url` is optional and defaults
to the NSE All Reports page. Each file must be a locally downloaded CSV or
CSV.GZ with the expected MII schema.

Import the complete manifest:

```bash
uv run ieal import-nse-mii-snapshots \
  --manifest data/reference/nse_mii_manifest.csv \
  --identity-output data/reference/nse_mii_identity_observations.csv \
  --status-output data/reference/security_status_observations.csv \
  --summary data/reference/nse_mii_import_summary.json
```

The command writes combined identity and status observations plus a
snapshot-by-snapshot import summary. It validates every file and explicit date
before writing outputs. The import summary records snapshot dates, row counts,
skipped rows, duplicate rows and warnings.

The batch outputs use dedicated `nse_mii_*` filenames so they do not overwrite
an existing single-snapshot identity file. They are regenerated from the
manifest on each run, not appended to prior batch output. Include every snapshot
needed for the intended historical coverage in the manifest.

Use the combined MII identity file as the resolver's dated identity input:

```bash
uv run ieal resolve-corporate-action-identities \
  --actions data/reference/corporate_actions.csv \
  --identities data/reference/nse_mii_identity_observations.csv \
  --market-identities data/reference/market_identity_observations.csv \
  --transitions data/reference/symbol_transitions.csv \
  --output-dir data/corporate_action_identity_audit
```

## Audit MII coverage for corporate actions

After importing snapshots, run an exact ex-date coverage audit:

```bash
uv run ieal audit-nse-mii-coverage \
  --actions data/reference/corporate_actions.csv \
  --identities data/reference/nse_mii_identity_observations.csv \
  --output-dir data/nse_mii_coverage
```

Repeat `--identities` to combine multiple canonical identity CSVs. The audit
writes one row per corporate action and a summary grouped by series and year.
It distinguishes an absent MII snapshot date from a snapshot that exists but
does not contain the action's exact symbol/series tuple. It also flags ISIN
mismatches and conflicting exact-date MII observations.

This is a coverage diagnostic, not a resolver. It does not use nearest dates,
infer validity intervals, or change corporate-action resolutions. A current
MII snapshot cannot establish historical identity.
