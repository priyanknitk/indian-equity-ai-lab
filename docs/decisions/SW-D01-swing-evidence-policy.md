# SW-D01: Swing pilot evidence policy

**Date:** 2026-12-14 (IST).
**Status:** Proposed for review. The cutoff and source versions are not frozen.
**Scope:** M0 decision record and return-blind evidence audit design. This is not
an experiment protocol, an execution model, or authorization to collect data.
See the [swing proposal](../swing-trading-proposal.md) and [charter](../project-charter.md).

## Decision

- **Universe:** Opt in to independently verified ordinary shares in NSE CM
  `EQ` for the pilot. Keep the base `EQ + SM` policy and exact-date
  membership outputs unchanged. `EQ`, an ISIN prefix, a current list, and a
  symbol/name heuristic do not establish historical instrument class. Keep
  membership, bar presence, classification, decision availability, and opening
  restrictions separate. Do not infer listing intervals from bars or substitute
  series, identities, or providers.
- **Calendar:** Reconstruct actual NSE CM sessions and phase timings from
  exchange notices, with amendments and exceptions versioned separately from
  normal hours. Reconcile against observed partitions. A missing expected
  session or unexplained extra partition blocks coverage for that interval.
  A missing instrument row in a present partition does not change the calendar
  or membership. The ingestion date-polling helper is not an independent calendar.
- **Cutoff:** Evaluate **20:00 IST on session T** as a regular-session
  candidate, not an exchange release-time claim. The final cutoff must be
  after the applicable close and have an explicit local timestamp per
  session; preserve the zone and normalize comparisons to UTC. For special
  sessions, record any same-session-date override in a versioned calendar
  schedule approved before scored use. Without a valid cutoff, report
  `cutoff_unset`. Do not move a cutoff to rescue late evidence, or admit
  next-morning revisions under this decision.
- **Decision-time evidence:** Except for the historical Bhavcopy exception
  defined in ST-D02, decision data qualifies for scored use only with
  independently verifiable publication of the **exact input version** by the
  cutoff or validated contemporaneous capture of that version. Prospective
  decisions require actual append-only capture by the cutoff. The comparison
  is inclusive (`<=`). Record payload hash, source and proof reference,
  effective time/interval, publication and capture times when known, and
  revision lineage. A hash establishes identity, not timing. A date label,
  import time, or uncorroborated file timestamp is not publication proof.
  A valid post-cutoff correction does not replace a valid earlier version;
  unresolved contradictory versions eligible at the same cutoff are
  conflicts. Known-late versions and missing timestamp proof are distinct
  reasons, neither usable for that scored decision. A retained official NSE CM
  Bhavcopy archive may support explicitly labeled historical diagnostics when
  its source URL, filename, trading date, original archive hash and normalized
  target hash all match. The label must be
  `historical_archive_assumption`; it does not establish the exact publication
  instant and must not be presented as a prospective or confirmatory claim.
- **Opening evidence:** Determine restrictions effective at the attempted
  open independently of the T cutoff. Require exact identity and relevant
  phase, status, band and lot/tick evidence before classifying the open as
  usable by preflight. Distinguish an observed source open, authorization to
  trade in that phase, and available opening capacity. A same-day after-close
  MII snapshot cannot stand in for pre-open evidence. Even affirmative
  restriction evidence and a valid daily open do not establish an available
  fill.
- **Corporate actions:** Audit source coverage from feature warm-up through
  terminal disposition. Verify decision-time event versions and resolved
  identity separately from the effective dates used for holdings. No matching
  event is not a clean finding unless event-source coverage is established.
  Action accounting, fee schedules and any opening-capacity proxy need their
  own approvals under SW-D02/D03; M1 measures evidence, not fills.

The alternatives rejected for this pilot are a weekday-derived calendar,
date-only availability, automatic overnight cutoff extension, and treating
series codes or the existence of a daily open as tradability evidence. These
would expand nominal coverage without demonstrating when data was known or
whether an entry could be attempted.

## Sources to qualify, not feeds approved for ingestion

| Evidence | Candidate and remaining qualification |
| --- | --- |
| Session and phase | [NSE market segment documentation](https://www.nseindia.com/static/products-services/equity-market-segment) and dated circulars. For example [CMTR/76941](https://archives.nseindia.com/content/circulars/CMTR76941.pdf) is a special-session schedule, not a historical calendar. Verify holiday lists, revisions, late/emergency changes, and actual occurrence independently of local partitions. |
| Daily prices and status | [NSE All Reports](https://www.nseindia.com/all-reports) and [exchange-to-member format references](https://www.nse.in/static/resources/forms-formats-members). Report dates and file formats do not prove when particular bytes were published. Existing normalized Bhavcopy/MII fields are inventory inputs, not release attestations. |
| Instrument class | [NSE securities lists](https://www.nseindia.com/static/market-data/securities-available-for-trading) expose separate product lists. Require historical versions with date and identity coverage, or verified exact-date instrument-class fields. Do not map undocumented MII codes or backfill from a current list. |
| Open-effective restrictions | Qualify dated NSE circulars or an authorized reference feed for instrument-level phase permissions, halts, price bands and tick/lot rules. General market-segment documentation cannot resolve per-instrument state. Audit opening/auction volume separately. |
| Actions, fees and benchmark | Inventory action announcements/revisions, official dated charge inputs and a versioned broad total-return benchmark. Require coverage and source authorization; do not infer a missing release time from an ex-date, or adopt older experiment charges. |

NSE's [website terms](https://www.nseindia.com/static/nse-terms-of-use)
prohibit systematic or automated collection on or in relation to the
website/app. Check the [NSE data usage policy](https://www.nseindia.com/static/market-data/nse-data-policy)
and the relevant agreement for each actual feed and intended access, storage,
and reporting. Public discoverability is not authorization. Use synthetic
fixtures and already-authorized local evidence only until the source owner
and usage rights are confirmed. This record does not authorize a scraper,
download job, capture schedule, or redistribution.

## Return-blind audit and promotion gates

1. **Inventory first.** Work from permitted source metadata without signals,
   orders or returns. Record per source/version and session: calendar
   coverage, exact-date versus provably timely records, known-late versus
   unverified latency, class/restriction coverage, liquidity-window coverage
   and action coverage. A retrospective retrieval cannot measure historical
   publication latency without version-bound proof. Keep all expected
   sessions and all eligible members in denominators, including members without
   bars. Distinguish "unknown denominator" if membership coverage is missing
   from an observed count of zero. Report special-session coverage separately.
2. **Freeze before semantic use.** From the return-blind inventory, record
   the chosen cutoff/exception schedule and coverage criteria, named source
   versions and permitted use, publication/capture proof, and restriction
   and classification rules. Have the owner approve those specifics before
   enabling any decision-valid preflight. Neither a short latency sample nor
   this record locks a trading window.
3. **Land M1 incrementally.** First implement calendar reconciliation, then
   version/availability evaluation, then separate decision and open preflight
   views. Preserve row-level evidence and reason codes in content-addressed
   manifests, with stable sort keys and deterministic rebuilds. Leave the
   existing universe, EQ panel and integrity gate unchanged. Do not open or
   reuse any frozen prospective evaluation as part of this audit.

See [Swing calendar audit](../swing-calendar-audit.md) for the first slice's
input contract and return-blind replay command.

| Slice | Acceptance cases |
| --- | --- |
| Calendar | A verified exceptional session is retained; missing/extra partitions and missing security rows have distinct outcomes. A timezone mismatch or missing special-session cutoff is rejected. |
| Availability | Exact-version proof at the boundary passes; date-only and late-unproven imports do not. A later revision leaves earlier decisions unchanged; an unresolved conflict blocks usability. Publication without contemporaneous local capture is insufficient in prospective mode. |
| Full preflight | Eligible members with no bars are retained; wrong series/provider and unresolved class/action conflicts fail closed; after-close status cannot certify the open. Coverage and stable hashes reproduce from pinned inputs; the existing integrity gate remains unchanged. |

If the inspected inputs contain no qualifying historical interval, persist
`BLOCKED_NO_ESTIMATE` with the manifest, coverage denominators and reasons.
Do not score historical performance from a date-aligned diagnostic or inspect
returns to choose replacement dates. Consider authorized append-only capture
as a separate change, without generating signals or changing the frozen
experiments.
