# Swing source qualification and acquisition plan

**Status:** Active functional checklist after approval of ST-D02--ST-D05.
NSE website files are accepted as the authorized source for this project;
publication/capture timing and content completeness must still be proved.

## Current outcome

The calendar gate is complete for the window `2026-11-11` through
`2026-12-11`: 22 sessions, 9 documented closures, 22 matched local partitions,
no calendar blockers. The generated inputs are
[`config/swing-calendar-2026-11-11.json`](../config/swing-calendar-2026-11-11.json)
and [`config/swing-calendar-2026-11-11.csv`](../config/swing-calendar-2026-11-11.csv).

The scan still reports `BLOCKED_NO_ESTIMATE` because existing local data lacks
payload-level release/capture receipts, exact historical ordinary-share
classification, and for execution/evaluation also opening restrictions/capacity,
dated fees/settlement and benchmark evidence.

## Qualification request

Use official NSE website products or another NSE-originated delivery channel.
Download and capture the exact payloads before the relevant cutoff, or retain
an explicit official publication receipt that proves historical availability.

| Need | Required product/sample detail | Acceptance evidence |
| --- | --- | --- |
| Calendar and phase | Actual NSE CM session record, normal and exceptional changes, phase/open/close times | Dated source, amendment lineage and timezone |
| MII/status and instrument class | Exact-date security master/security status plus historical ordinary-share classification and series/instrument identity | Dated version, unique keys, revision history and documented class values |
| EOD prices | Official CM EOD/historical OHLC, volume, turnover, trades, ISIN, series and instrument ID | Original payload, schema, release timestamp or contemporaneous receipt, and hash |
| Opening evidence | Open/auction price plus exact instrument restrictions, bands, lot/tick and available opening quantity or an approved capacity product | Same-session effective time, source lineage and verified units |
| Historical order/trade | CM historical order/trade package only if needed for opening-capacity research | Licensed scope, field specification, latency, retention and permitted derived outputs |
| Corporate actions | Versioned split/bonus and other action announcements with effective, announcement and revision times | Exact identity resolution and revision lineage |
| Costs/settlement | Dated exchange, clearing, statutory and broker-independent fee/settlement components | Effective date, basis, rounding, taxes and source authority |
| Benchmark | Licensed broad NSE cash-equity total-return series with valuation/dividend basis | Versioned history and permitted comparison/reporting rights |

## Qualification questions

The vendor/source owner must answer in writing:

1. Are internal research, local storage, derived model inputs and redacted
   reports permitted?
2. Is redistribution, publication of row-level facts, model training or
   provider transfer prohibited?
3. What original payload version and release time is available, and can each
   historical correction be obtained separately?
4. Are release timestamps publication attestations or only file-generation or
   retrieval timestamps?
5. Does a historical product include exact ordinary-share/instrument
   classification and point-in-time identities, or only the current version?
6. Does opening data include executable quantity, auction volume, restrictions,
   circuit limits and tradability by phase? If not, name the separate source.
7. What are the retention, security, access-control and audit requirements?
8. Can outputs be reproduced with a stable payload hash and schema version?
9. Are any web terms or systematic-access restrictions superseded by the
   proposed agreement, and through which licensed endpoint?

## Minimum proof package

Before any scan is enabled, retain:

- Executed license/data-rights authority and intended-use record.
- Delivery channel and endpoint documentation.
- Schema/version specification.
- Original sample payload plus byte hash.
- Publication or contemporaneous capture receipts.
- Exact session/calendar and special-session amendments.
- Sample exact identity/class/restriction/action versions.
- Coverage and gap audit with denominators and row-level reasons.
- Approved ST-D02 manifest mapping each payload to evidence kind and cutoff.
- Security/retention owner and incident contact.

## Official reference leads

- [NSE Data Sharing & Usage Policy](https://www.nseindia.com/static/market-data/nse-data-policy):
  defines licensed market data broadly and restricts usage/redistribution.
- [NSE Data and Info Vending](https://www.nseindia.com/static/nse-data-and-analytics/data-information-vending):
  advertises EOD/historical and corporate-data services.
- [NSE securities available for trading](https://www.nseindia.com/static/market-data/securities-available-for-trading):
  a current-product inventory, not proof of historical classification.
- [NSE historical order/trade specification](https://nsearchives.nseindia.com/web/sites/default/files/inline-files/Hist_Order_Trade_Data_1.14.pdf):
  a schema lead for a separately licensed historical product.
- [NSE market timings and holidays](https://www.nseindia.com/resources/exchange-communication-holidays):
  official schedule lead; reconcile dated circulars and actual amendments.
- [NSE index data subscription](https://www.nseindia.in/static/nse-indices/index-data-subscription)
  and [total-return-index basis](https://www.nseindia.com/static/products-services/indices-total-returns-index):
  benchmark acquisition and definition leads.

Until the minimum functional proof package is complete, use synthetic fixtures
and local diagnostics only.

## Generating the deterministic qualification package

Run `ieal swing readiness` to inspect current local datasets, enumerate
gate-by-gate blockers (ST-02 scan, ST-04..06 execution/evaluation, and ST-07
paper operation), and emit deterministic schema-v1 templates under
`<output-dir>/qualification_package/` (`source_qualification_checklist.json`,
`evidence_manifest.template.json`, `calendar_notice_spec.template.json`, and
`instrument_class_import_spec.template.json`):

```bash
uv run ieal swing readiness \
  --as-of 2025-12-22 \
  --calendar-file config/swing-evidence-window-2025-12-18.candidate.csv \
  --output-dir /path/to/new/readiness-package
```
