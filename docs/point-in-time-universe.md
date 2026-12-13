# Point-in-time investable universe

## Definition

The point-in-time universe is evidence for a decision made **after the close
of a decision date** for the **next locally observed NSE CM trading session**.
The output retains both `decision_date` and `trade_date`.

Membership is based on exact-date NSE CM MII security-status evidence. Market
data is separate evidence used for availability and optional tradability
filters. It is not a source of listing or eligibility status.

Example:

```bash
uv run ieal build-point-in-time-universe \
  --start 2026-12-10 \
  --end 2026-12-10 \
  --status-observations data/reference/nse_mii_security_status_observations.csv \
  --data-dir data/raw \
  --series EQ,SM \
  --liquidity-lookback 20 \
  --output-dir data/point_in_time_universe
```

The default series policy is `EQ,SM`. Series stay distinct. `BE`, `ST`, `T0`,
block-deal series, ETFs in other series, debt, warrants, REITs and InvITs are
not silently merged into this default.

## Membership states

For each exact MII observation date:

- `eligible`: deletion flag is `N`, normal-market eligibility is `1`, and
  status is an active/pre-open state (`1`, `2`, `4`, `5`, or `6`).
- `ineligible`: deletion is `Y`, eligibility is `0`, or status is suspended.
- `unknown`: no exact MII snapshot/status evidence is available for the
  decision date. Market-observed rows may be emitted as unknown candidates.
- `conflict`: contradictory status/eligibility evidence, or multiple distinct
  eligible exchange identities for one canonical `ISIN + series`.

`unknown` is never treated as eligible. A missing MII snapshot is not
backfilled from a previous or future snapshot.

One output row represents one canonical `ISIN + series` identity. When an old
symbol/series row is ineligible or deleted and one current row for the same
ISIN is eligible, the current exact-date identity is emitted once. Two
simultaneously eligible exchange identities are surfaced as a conflict.

## Market-data and tradability evidence

Market availability is evaluated separately from membership on the decision
date. An eligible security remains eligible when it did not trade that day;
its market fields are null and `market_data_available` is false.

Optional tradability filters are not part of base membership. The builder can
apply:

- minimum decision-date close,
- minimum average volume over an observed-session lookback,
- minimum average traded value over that lookback,
- minimum distinct market-observation dates.

The lookback uses observed `nse_cm_all_series` date partitions on or before the
decision date. It never uses the future trade-date row and does not infer
sessions from weekdays. When no filters are configured, eligible rows are
labelled `eligible_without_filters`; ineligible/conflicted/unknown rows are
`not_evaluated` for tradability.

When an instrument has multiple source sessions on one date, daily volume and
turnover are aggregated before computing lookback averages. Raw row counts and
distinct observation dates are both retained.

## Output

One Parquet file is written per decision date:

```text
data/point_in_time_universe/
  year=2026/
    decision_date=2026-12-10.parquet
  summary.json
```

Each row retains:

- decision and next-session trade dates,
- ISIN, exact observed symbol, series and exchange instrument ID,
- membership/eligibility state and reason,
- MII evidence date and source,
- market availability and decision-date OHLCV summary,
- lookback/tradability evidence,
- series and timing policy.

The summary records input hashes, market-manifest fingerprint, exact MII
coverage, missing status dates, membership counts, tradability counts, output
paths, and every policy parameter.

Existing daily outputs and summaries are not overwritten unless `--overwrite`
is passed explicitly.

## Coverage and limitations

- Exact MII status snapshots currently cover every locally observed NSE market
  date from 2024-02-05 through 2026-12-11, plus some non-market snapshot dates.
- For earlier dates, status evidence is incomplete. Market observations can be
  emitted as `unknown`, but securities that did not trade cannot be enumerated
  from Bhavcopy.
- A Bhavcopy absence is not delisting, suspension, or ineligibility evidence.
- `EQ` alone does not distinguish ordinary shares from ETFs. The default is an
  exchange-series policy, not a complete instrument-classification policy.
- The exact MII snapshot is after market close. This model intentionally uses
  it only for a next-session decision, not for a pre-open same-day decision.
- The next session is taken from the local observed NSE CM date partitions. It
  is not inferred from a weekday calendar and is never used in membership or
  liquidity calculations.

## Audit invariants

- No future MII observation can affect a prior decision date.
- No future market bar can affect a prior lookback or tradability filter.
- An eligible MII row remains eligible when its market row is absent.
- `unknown` never passes as eligible.
- Symbol transitions cannot create duplicate canonical members when one ISIN
  has only one eligible identity.
- Series remain distinct.
- Repeated runs are deterministic when inputs and policy are unchanged.
