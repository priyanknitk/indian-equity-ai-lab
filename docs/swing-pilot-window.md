# Return-blind swing pilot window: 2025-12-18 through 2025-12-23

**Outcome: `BLOCKED_NO_ESTIMATE`.** A candidate calendar reconciled with all
four local partition dates and two weekend closures. No decision or opening
version had qualified timing evidence. This is a coverage check, not an
estimate of historical release latency or an approval of the 20:00 IST cutoff.

The window is the existing KMEW integrity sample plus its next scheduled
session. It is not an independent or scored holdout. The
[candidate calendar CSV](../config/swing-evidence-window-2025-12-18.candidate.csv)
uses the [2025 NSE CM holiday circular](https://nsearchives.nseindia.com/content/circulars/CMTR65587.pdf)
and [NSE normal market timings](https://betanseapi.nseindia.com/static/market-data/market-timings),
with the expected weekend closures and provisional 20:00 IST cutoffs.
The annual notice and regular hours do not establish that every actual
session and phase proceeded as scheduled. The CSV is diagnostic, not an
authenticated historical calendar.

```bash
uv run ieal audit-swing-evidence \
  --start 2025-12-18 \
  --end 2025-12-23 \
  --calendar-file config/swing-evidence-window-2025-12-18.candidate.csv \
  --output-file /path/to/new/evidence-window.json
```

Two local runs returned exit 1 and byte-identical JSON (SHA-256
`67a0a53c0104322751ce331c99df3632dac9db87ac97bbd5e35474c0cb53fdeb`).
The audit counted 9,596 eligible instrument-sessions, of which 9,479 had a
valid exact-identity decision-date EQ bar. This is not an opening fill count.
The final displayed session provides a next open for the preceding
decision; its own successor is outside this audit range.

| Required proof | What was found |
| --- | --- |
| Exact-version release or contemporaneous capture | All four local normalized Bhavcopy manifests record retrieval on 2026-12-13 UTC, not release in December 2025. The local MII manifest supplies observation dates, not release receipts. The action schema has a date-only announcement field, not a version-bound receipt. No qualifying evidence manifest was supplied. |
| Historical class and opening status | No exact historical ordinary-share classification or versioned in-force phase, restriction and lot/tick/band evidence was supplied. The daily open, even if observed, does not establish these or available opening capacity. |
| Authorized alternatives | [NSE Data & Analytics](https://www.nse.in/static/nse-data-and-analytics/data-information-vending) advertises [historical capital-market order/trade data and EOD products](https://www.nse.in/static/market-data/eod-historical-data-subscription). These are leads, not proof of payload-level release receipts or complete point-in-time reference files. |

For source qualification, obtain written confirmation of permitted research,
storage and reporting, sample original versioned payloads and release/capture
receipts, the actual session/amendment record, exact historical class/action
coverage, and open-effective restrictions. Ask separately whether opening
trade or auction evidence provides usable quantity. No feed was ordered or
collected. If historical proof cannot be supplied, use an authorized
append-only capture channel to measure latency without producing signals.

## Synthetic simulator slice

`research/swing_synthetic.py` replays in-memory fixture opens only. Tests
exercise explicit next-open gaps, concurrent positions, timed exits and
retries, exact-series non-fills, per-open capacity, integer lots, split
quantity changes, fees and unsettled cash. An unresolved held mark withholds
NAV for that day and blocks the replay; terminal positions or unsettled
proceeds also leave blockers. The fixture supplies the fee, lot, tick,
capacity and settlement lag; these are not NSE execution assumptions.

There is no CLI, strategy, market-data adapter, or production fill policy.
Apply [SW-D02/D03](swing-trading-proposal.md#decisions-requiring-approval)
before wiring real inputs or evaluating performance.
