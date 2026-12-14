# Swing evidence audit

`ieal audit-swing-evidence` combines the [swing calendar](swing-calendar-audit.md),
canonical NSE CM MII status, local official-provider bars, and optional
evidence-version receipts. It implements the return-blind inventory in
[SW-D01](decisions/SW-D01-swing-evidence-policy.md). Use already-authorized
local inputs only. It does not fetch data, read experiment results, or
calculate signals or returns.

```bash
uv run ieal audit-swing-evidence \
  --start 2025-12-18 \
  --end 2025-12-23 \
  --output-file /path/to/new/evidence-audit.json
```

Use `--calendar-file` for an independently supplied calendar and explicit
cutoffs. Without it, local rows are date-aligned diagnostics: the scheduled
session count and next open remain unknown. Include at least 20 preceding
scheduled sessions in the range to check liquidity-window completeness for a
particular decision, and include the next scheduled session to inspect an open.
For reproducible input replay use a stable local snapshot; the report pins
its calendar, canonical MII CSV, read partitions and evidence manifest by hash.

## Optional exact-version manifest

Supply `--evidence-file` as JSON with `schema_version: 1` and `versions`, an
array of entries:

| Field | Meaning |
| --- | --- |
| `kind` | `mii`, `bhavcopy`, `instrument_class`, `corporate_actions`, `costs`, `benchmark`, `opening_restrictions`, or `opening_capacity`. |
| `session`, `source` | Exact applicable ISO session date and source identifier. |
| `artifact`, `sha256` | Local file path (relative to the manifest, or absolute) and the lowercase SHA-256 of those bytes. |
| `supersedes` | Optional hash of the replaced version from the same source, kind and session; supply referenced versions in the manifest as well. |
| `publication`, `capture` | Optional objects with `at` (timestamp with explicit UTC offset) and `ref` (evidence receipt reference). Omit when there is no receipt. An observation date, bulk import timestamp, or a retrieval unbound to the exact payload is not a receipt. |

The auditor recomputes each artifact hash. Historical mode compares supplied
publication or capture receipts to the inclusive cutoff. `--prospective`
requires a capture receipt. A known-late version cannot displace a timely
version; competing timely versions without unambiguous lineage are a
conflict. Restriction and opening-capacity receipts are checked at the
independently scheduled next open, not T's cutoff or the next day's close.
Versions are inventoried by their claimed session; a receipt is not parsed
as evidence of what an instrument was allowed to do during that phase.

`timely_attested` means the local payload hash matches and a supplied
timestamp meets the bound. The auditor does **not** authenticate receipts,
validate source licensing, or prove that a supplied artifact generated the
canonical MII or Parquet inputs. Do not attach release or capture timestamps
to derived or retroactively reconstructed files unless they prove timing of
those exact bytes.

## Read the report

- `coverage` keeps membership denominators separate from bars, decision-time
  versions, and opening versions. `eligible_members: null` means no exact
  membership snapshot, not zero eligible members. `decision_rows` include
  eligible members even if their market partition or exact bar is missing.
- `opening_rows` use only the calendar successor and exact decision identity
  in the official EQ partition. An `observed_open_only` row is not evidence of
  order eligibility or opening depth. No BE/SM, alternate provider or symbol
  substitution is attempted.
- The liquidity window counts exact positive observed bars over the previous
  20 scheduled sessions; no observed-file gap is skipped. A full observed
  window is still unqualified until timestamp and source linkage is approved.

This inventory writes `BLOCKED_NO_ESTIMATE` (exit 1), even with timely
attestations, because source qualification, cutoff approval and
instrument-level action/class/restriction binding are not established by its
inputs. Bad inputs and existing output paths fail separately (exit 2).
Do not feed its artifacts into experiment or simulated execution code.

See the [return-blind pilot window](swing-pilot-window.md) for a reproducible
candidate-calendar run and the evidence still needed to qualify it.
