"""Fixed-rule, point-in-time EXP-001 portfolio simulation."""

import math
import random
from dataclasses import dataclass
from datetime import date
from statistics import mean, stdev
from typing import NamedTuple

Identity = tuple[str, str, str]
PROXY: Identity = ("INF204KB14I2", "10576", "EQ")
STRATEGIES = ("momentum_volume", "momentum_only")
BENCHMARK = "niftybees_proxy"
BOOKS = (*STRATEGIES, BENCHMARK)


class ExperimentError(ValueError):
    """Invalid evidence or an experiment invariant failed."""


@dataclass(frozen=True)
class Protocol:
    experiment_id: str
    protocol_version: int
    exit_policy: str
    panel_start: date
    panel_end: date
    evaluation_start: date
    momentum_sessions: int
    volume_sessions: int
    min_average_turnover_inr: float
    volume_weight: float
    positions: int
    holding_sessions: int
    fold_periods: int
    cost_bps: int
    sensitivity_bps: list[int]
    bootstrap_samples: int
    bootstrap_block_periods: int
    bootstrap_min_periods: int
    bootstrap_seed: int

    def __post_init__(self) -> None:
        integers = (
            self.momentum_sessions,
            self.volume_sessions,
            self.positions,
            self.holding_sessions,
            self.fold_periods,
            self.bootstrap_samples,
            self.bootstrap_block_periods,
            self.bootstrap_min_periods,
        )
        costs = self.sensitivity_bps
        if (
            self.experiment_id != "EXP-001"
            or type(self.protocol_version) is not int
            or (self.protocol_version, self.exit_policy)
            not in {(1, "strict_eq_only"), (2, "verified_eq_to_be")}
            or any(
                type(day) is not date
                for day in (self.panel_start, self.evaluation_start, self.panel_end)
            )
            or not self.panel_start < self.evaluation_start < self.panel_end
            or any(type(n) is not int or n <= 0 for n in integers)
            or not 0 < self.volume_weight < 1
            or not math.isfinite(self.min_average_turnover_inr)
            or self.min_average_turnover_inr <= 0
            or type(self.cost_bps) is not int
            or type(self.bootstrap_seed) is not int
            or not isinstance(costs, list)
            or any(type(cost) is not int or not 0 <= cost < 10_000 for cost in costs)
            or costs != sorted(set(costs))
            or 0 not in costs
            or self.cost_bps not in costs
            or self.bootstrap_block_periods > self.bootstrap_min_periods
            or self.bootstrap_samples < 100
        ):
            raise ExperimentError("Invalid EXP-001 protocol")

    @property
    def lookback(self) -> int:
        return max(self.momentum_sessions, self.volume_sessions)


class Bar(NamedTuple):
    open: float
    close: float
    volume: int
    turnover: float
    factor: float


class Signal(NamedTuple):
    identity: Identity
    momentum: float
    relative_volume: float
    score: float


def eligible_history(
    history: list[dict[Identity, Bar]],
    members: dict[Identity, str],
    *,
    lookback: int,
    volume_sessions: int,
    min_average_turnover_inr: float,
) -> dict[Identity, list[Bar]]:
    """Filter the point-in-time universe using the common historical eligibility rules."""
    if len(history) != lookback + 1:
        raise ExperimentError("Feature history does not cover the configured lookback")
    eligible = {}
    for identity in members:
        if not identity[0].startswith("INE"):
            continue
        bars = [day.get(identity) for day in history]
        if any(bar is None or bar.volume <= 0 or bar.turnover <= 0 for bar in bars):
            continue
        if mean(bar.turnover for bar in bars[-1 - volume_sessions : -1]) < min_average_turnover_inr:
            continue
        eligible[identity] = bars
    return eligible


def rank(
    history: list[dict[Identity, Bar]],
    members: dict[Identity, str],
    protocol: Protocol,
    *,
    rebase: bool = False,
) -> dict[str, list[Signal]]:
    """Rank using only the contiguous history through the decision close."""
    eligible = eligible_history(
        history,
        members,
        lookback=protocol.lookback,
        volume_sessions=protocol.volume_sessions,
        min_average_turnover_inr=protocol.min_average_turnover_inr,
    )
    features = {}
    for identity, bars in eligible.items():
        current = bars[-1]
        base = bars[-1 - protocol.momentum_sessions]
        volume_bars = bars[-1 - protocol.volume_sessions : -1]
        scale = current.factor if rebase else 1.0
        momentum = (current.close / scale) / (base.close / scale) - 1
        relative_volume = (current.volume / (current.factor / scale)) / mean(
            bar.volume / (bar.factor / scale) for bar in volume_bars
        )
        features[identity] = round(momentum, 12), round(relative_volume, 12)

    def percentiles(column: int) -> dict[float, float]:
        values = sorted({pair[column] for pair in features.values()})
        return {value: i / max(1, len(values) - 1) for i, value in enumerate(values)}

    momentum_pct, volume_pct = percentiles(0), percentiles(1)
    ranked = {}
    for name in STRATEGIES:
        weight = protocol.volume_weight if name == STRATEGIES[0] else 0
        signals = [
            Signal(
                identity,
                momentum,
                volume,
                round((1 - weight) * momentum_pct[momentum] + weight * volume_pct[volume], 12),
            )
            for identity, (momentum, volume) in features.items()
        ]
        ranked[name] = sorted(signals, key=lambda row: (-row.score, row.identity))
    return ranked


class Period(NamedTuple):
    decision: date
    dates: list[date]
    members: dict[Identity, str]
    rankings: dict[str, list[Signal]]


def schedule(dates: list[date], protocol: Protocol) -> list[int]:
    start = next((i for i, day in enumerate(dates) if day >= protocol.evaluation_start), -1)
    if start < protocol.lookback:
        raise ExperimentError("Insufficient warm-up or no evaluation start in the panel")
    decisions = list(
        range(start, len(dates) - protocol.holding_sessions - 1, protocol.holding_sessions)
    )
    if not decisions:
        raise ExperimentError("No complete forward holding periods")
    return decisions


def walk_forward(
    dates: list[date],
    bars: dict[date, dict[Identity, Bar]],
    membership: dict[date, dict[Identity, str]],
    protocol: Protocol,
) -> list[Period]:
    periods = []
    for i in schedule(dates, protocol):
        decision = dates[i]
        history = [bars[day] for day in dates[i - protocol.lookback : i + 1]]
        if decision not in membership:
            raise ExperimentError(f"Missing point-in-time membership for {decision}")
        members = membership[decision]
        rankings = rank(history, members, protocol)
        # Rebase each name to the decision-date factor to remove any later common adjustment.
        replay = rank(history, members, protocol, rebase=True)
        if any(
            [row.identity for row in rankings[name]] != [row.identity for row in replay[name]]
            for name in STRATEGIES
        ):
            raise ExperimentError(f"Adjustment-rebased ranking mismatch on {decision}")
        if not rankings[STRATEGIES[0]]:
            raise ExperimentError(f"No eligible names with complete features on {decision}")
        periods.append(
            Period(decision, dates[i + 1 : i + protocol.holding_sessions + 2], members, rankings)
        )
    return periods


class Ledger(NamedTuple):
    returns: list[float]
    turnover: float
    fees: float
    fills: list[bool]
    exit_dates: dict[Identity, date]


class SuccessorExit(NamedTuple):
    as_of: date
    identity: Identity
    symbol: str
    raw_open: float
    adjusted_open: float
    source_row_sha256: str


def trade(
    dates: list[date],
    bars: dict[date, dict[Identity, Bar]],
    picks: list[Identity],
    slots: int,
    bps: int,
    *,
    require_entry: bool = False,
    successors: dict[tuple[date, Identity], SuccessorExit] | None = None,
    mark_recoveries: dict[tuple[date, Identity], float] | None = None,
    blocked_entries: set[tuple[date, Identity]] | None = None,
) -> Ledger:
    """Buy equal budget slots and sell at the final open or a verified successor open."""
    rate = bps / 10_000
    entries = bars[dates[0]]
    fills = [
        identity in entries
        and (blocked_entries is None or (dates[0], identity) not in blocked_entries)
        for identity in picks
    ]
    if require_entry and not all(fills):
        raise ExperimentError(f"Benchmark required at the open on {dates[0]}")
    weights = {
        identity: (1 / slots) / (1 + rate) / entries[identity].open
        for identity, filled in zip(picks, fills, strict=True)
        if filled
    }
    buy = len(weights) / slots / (1 + rate)
    cash = 1 - len(weights) / slots
    prior = 1.0
    returns = []
    exit_dates = {}
    sold = 0.0
    for day in dates[1:]:
        marks = []
        for identity, size in list(weights.items()):
            recovery = mark_recoveries.get((day, identity)) if mark_recoveries else None
            if recovery is not None:
                cash += size * recovery
                del weights[identity]
                continue
            successor = successors.get((day, identity)) if successors else None
            observed = bars[day].get(identity)
            if successor is not None:
                price = successor.adjusted_open
            elif observed is not None:
                price = observed.open
            else:
                raise ExperimentError(f"Missing held identity open on {day}: {identity}")
            amount = size * price
            if successor is not None or day == dates[-1]:
                sold += amount
                cash += amount * (1 - rate)
                exit_dates[identity] = day
                del weights[identity]
            else:
                marks.append(amount)
        nav = cash + math.fsum(marks)
        returns.append(nav / prior - 1)
        prior = nav
    return Ledger(returns, buy + sold, rate * (buy + sold), fills, exit_dates)


def metrics(returns: list[float]) -> dict[str, float | None]:
    nav = peak = 1.0
    max_drawdown = 0.0
    for value in returns:
        nav *= 1 + value
        peak = max(peak, nav)
        max_drawdown = min(max_drawdown, nav / peak - 1)
    sigma = stdev(returns) if len(returns) > 1 else 0.0
    return {
        "total_return": nav - 1,
        "cagr": nav ** (252 / len(returns)) - 1,
        "annualized_volatility": sigma * math.sqrt(252),
        "sharpe_zero_rf": mean(returns) * math.sqrt(252) / sigma if sigma else None,
        "max_drawdown": max_drawdown,
        "daily_hit_rate": mean(value > 0 for value in returns),
    }


def compounded(returns: list[float]) -> float:
    return math.prod(1 + value for value in returns) - 1


def confidence(
    strategy: list[float], benchmark: list[float], protocol: Protocol
) -> dict[str, object]:
    return paired_confidence(
        strategy,
        benchmark,
        min_periods=protocol.bootstrap_min_periods,
        block_periods=protocol.bootstrap_block_periods,
        samples=protocol.bootstrap_samples,
        seed=protocol.bootstrap_seed,
    )


def paired_confidence(
    strategy: list[float],
    benchmark: list[float],
    *,
    min_periods: int,
    block_periods: int,
    samples: int,
    seed: int,
) -> dict[str, object]:
    pairs = [math.log1p(a) - math.log1p(b) for a, b in zip(strategy, benchmark, strict=True)]
    count = len(pairs)
    result = {
        "periods": count,
        "geometric_relative_return_per_period": math.expm1(mean(pairs)),
        "relative_hit_rate": mean(value > 0 for value in pairs),
        "compounded_relative_return": math.expm1(sum(pairs)),
        "ci_95": None,
    }
    if count < min_periods:
        return result
    rng = random.Random(seed)
    width = block_periods
    estimates = []
    for _ in range(samples):
        indices = [
            (start + k) % count
            for start in (rng.randrange(count) for _ in range(math.ceil(count / width)))
            for k in range(width)
        ][:count]
        estimates.append(math.expm1(sum(pairs[j] for j in indices) / count))
    estimates.sort()
    last = len(estimates) - 1
    result["ci_95"] = [estimates[round(last * q)] for q in (0.025, 0.975)]
    return result
