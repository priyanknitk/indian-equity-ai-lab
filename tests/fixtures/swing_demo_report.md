# DEMO / SCRIPTED - Swing Daily Report

**Status:** `DEMO_SCRIPTED`
**Decision session:** `2025-01-10`
**Next actual session:** `2025-01-13`
**Snapshot:** `snapshot-2025-01-10`

> This fixture contains no modeled fills and no performance estimate.

## Coverage

| Stage | Count |
| --- | ---: |
| shortlisted | 2 |
| reviewed | 2 |
| accepted | 1 |
| rejected | 1 |
| prior_positions | 1 |
| due_exits | 1 |

## Ranked reviews

| Rank | Symbol | Action | Reasons | Thesis | Invalidation | Decision hash |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | ALPHA | **ACCEPT** | RANGE_BREAK_CONFIRMED | The supplied adjusted close cleared the supplied prior range high. | The next verified open is unavailable or contradicts the packet. | `a5e031e4cefa` |
| 2 | BETA | **REJECT** | WEAK_BREAKOUT_DISTANCE | The supplied breakout distance is smaller than the scripted acceptance threshold. | No entry is proposed; a new snapshot is required for reconsideration. | `5381ac8310f2` |

## Holdings and due exits

- `position-gamma-1`: 10 GAMMA; entry `2025-01-06`, due `2025-01-13`; mark `observed`. **DUE EXIT**

## Prior decision review

- `decision-delta-2025-01-03` from `2025-01-03`: REJECT -> `rejected_as_recorded`. The recorded rejection is retained without reconstructing hindsight.
- `decision-gamma-2025-01-03` from `2025-01-03`: ACCEPT -> `no_execution_evidence`. The decision is now reviewed as a held position; execution evidence is unavailable in this demo.

## Next actions

- Review and independently authorize every accepted candidate at the next session.
- Reconcile mandatory exits before considering new entries.
- Do not treat this scripted report as a fill, return, or trading instruction.

## Boundaries

- No broker, fill, price path, or performance simulator was used.
- Missing execution evidence is not a successful empty signal.
