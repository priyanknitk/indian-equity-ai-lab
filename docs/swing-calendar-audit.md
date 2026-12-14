# Swing calendar audit

The calendar slice of [SW-D01](decisions/SW-D01-swing-evidence-policy.md)
compares an independently supplied NSE CM calendar with local normalized
Bhavcopy partition paths. It does not read OHLCV, certify the calendar source,
decide eligibility, or evaluate returns.

```bash
uv run ieal audit-swing-calendar \
  --start 2025-12-18 \
  --end 2025-12-22 \
  --calendar-file /path/to/qualified-calendar.csv \
  --output-file /path/to/new/calendar-audit.json
```

Use a UTF-8 CSV with header `date,kind,open_at,close_at,cutoff_at,source_ref`.
Supply one row per **civil date**, including weekends and holidays explicitly
documented as `closed`; omission means unknown, not closed. Use `regular`
or `special` for trading sessions, with offset-bearing `Asia/Kolkata` open and
close timestamps on that date. Supply a source reference per day pointing
to the corresponding version of the schedule or closure evidence. Closed
rows leave all times empty. Leave `cutoff_at` empty if unset, including on
special sessions without a documented cutoff. A supplied cutoff must be
after close on the same local date and is also reported in UTC. The audit
never assumes 20:00 IST or derives a schedule from weekdays or market files.

The JSON records the calendar hash, daily evidence and counts. It distinguishes
an expected session missing its partition, a closed date with an unexpected
partition, and a date with no calendar evidence. The next scheduled session
within the requested interval never skips a missing partition; an unknown
calendar day breaks the successor chain. Include the next session in the
interval when checking succession. An absent instrument row is out of scope,
not evidence of a missing session or delisting.

`CALENDAR_MATCHED` (exit 0) means the supplied schedule matched official
provider partition paths in the interval and all its sessions had explicit
cutoffs. It does not verify those cutoffs, partition contents, or publication
timestamps. `BLOCKED_NO_ESTIMATE` (exit 1) preserves the report even when dates,
cutoffs, or partitions are missing or unexpected. Omit `--calendar-file` to
inventory local partition presence without a schedule: the expected-session
denominator is unknown and the result is blocked. Malformed inputs or an
existing output path fail separately (exit 2).

Use the [swing evidence audit](swing-evidence-audit.md) to extend this report
with date-aligned membership, exact bars and supplied timing evidence.

## Authoring and amending multi-session calendars

Use `ieal swing calendar-build` to compile a strict `CalendarNoticeSpec` JSON
(from dated NSE circulars and holiday schedules) and/or merge disjoint base
calendar CSVs with ordered dated amendment CSVs:

```bash
uv run ieal swing calendar-build \
  --spec /path/to/calendar_notice_spec.json \
  --amendment /path/to/special_session_amendment.csv \
  --min-sessions 22 \
  --require-cutoffs \
  --output-file /path/to/new/qualified-calendar.csv
```

The builder never reads market partitions, never assumes weekend closures unless
explicitly declared in the notice spec with a source reference, and never fills
a special-session cutoff automatically. It fails closed on civil-date gaps,
overlapping base dates, colliding holiday/special-session dates, or existing
output files.
