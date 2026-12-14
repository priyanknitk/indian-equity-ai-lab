# ST-D03: Swing AI model access

**Date:** 2026-12-14 (IST).
**Status:** Approved.
**Scope:** ST-03 candidate review only.

## Decision

Use **offline recorded or local scripted review only**. No provider call is
authorized, and no private market data, credentials or research records may
leave the machine.

Approved metadata requirements:

- Versioned prompt and schema.
- Caller-supplied model/provider/revision and decoding settings.
- Exact candidate packet, evidence references and input hashes.
- Bounded calls, retries, elapsed time and token/cost accounting.
- Cached replay keyed by candidate packet, prompt, schema, model revision and
  decoding settings.
- One structurally valid decision per candidate.

An unresolved model/cache failure suppresses all new AI entries for the
session. It does not silently become a mechanical acceptance. Mandatory exit
handling remains separate.

## Permitted fields

Only versioned scan facts: exact dated identity, breakout summary, trailing
adjusted closes, turnover, rank and supporting evidence IDs. The reviewer
receives no tools, web lookup, future bars, broker state, portfolio P&L, news
or hidden outcomes.

## Alternatives rejected

- Any default cloud provider.
- Sending source payloads, ISIN-level private data or credentials to an
  unspecified service.
- Rerolling a rejection or replaying through a different model without a new
  protocol version.

## Enforcement

`ieal swing review --reviewer recorded` is the only enabled CLI reviewer.
ST-03 tests enforce cache identity, response/schema matching, evidence
references, bounded failure and whole-session degradation.

Any provider change requires a new approval containing provider/model, data
rights, fields, retention, revision, latency, call, token and spend ceilings.
