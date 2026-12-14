"""Fail-closed paired evaluation of frozen baseline and AI replay books."""

import hashlib
import json
import math
import random
import shutil
import tempfile
from collections.abc import Sequence
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from itertools import pairwise
from pathlib import Path

from pydantic import ValidationError

from indian_equity_ai.swing.contracts import (
    BookMetrics,
    BookReplay,
    BootstrapSummary,
    EvaluationProtocol,
    EvaluationResult,
    PairedReturn,
    ReplayResult,
    canonical_hash,
)
from indian_equity_ai.swing.runner import ReplayError, assert_hash_chain

DECIMAL_PLACES = Decimal("0.000000000001")


class EvaluationError(RuntimeError):
    """Raised for malformed or tampered evaluation inputs."""


def load_replay_result(path: Path) -> ReplayResult:
    try:
        result = ReplayResult.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError) as exc:
        raise EvaluationError(f"Cannot load swing replay result {path}: {exc}") from exc
    try:
        assert_hash_chain(result)
    except ReplayError as exc:
        raise EvaluationError(str(exc)) from exc
    return result


def load_protocol(path: Path, replay: ReplayResult) -> EvaluationProtocol:
    try:
        protocol = EvaluationProtocol.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError) as exc:
        raise EvaluationError(f"Cannot load evaluation protocol {path}: {exc}") from exc
    if protocol.frozen_replay_chain != replay.state_hashes["chain"]:
        raise EvaluationError("Protocol is frozen to a different replay hash chain")
    if protocol.protocol_id != replay.protocol_id:
        raise EvaluationError("Protocol and replay IDs do not match")
    return protocol


def _decimal_ratio(numerator: int, denominator: int) -> Decimal:
    if denominator <= 0:
        raise EvaluationError("NAV denominator must be positive")
    with localcontext() as context:
        context.prec = 28
        return (Decimal(numerator) / Decimal(denominator)).quantize(
            DECIMAL_PLACES, rounding=ROUND_HALF_EVEN
        )


def _daily_series(book: BookReplay) -> tuple[list[date], list[int], list[Decimal]]:
    sessions = []
    navs = []
    exposures = []
    for transition in book.transitions:
        if transition.state.session is None:
            raise EvaluationError("Transition has no session")
        if transition.nav_paise is None:
            raise EvaluationError(
                f"Required NAV is unknown for {book.book} on {transition.state.session}"
            )
        sessions.append(transition.state.session)
        navs.append(transition.nav_paise)
        gross = sum(
            position.quantity * transition.state.marks[position.identity.isin]
            for position in transition.state.positions
        )
        exposures.append(_decimal_ratio(gross, transition.nav_paise))
    return sessions, navs, exposures


def _returns(navs: Sequence[int]) -> list[Decimal]:
    return [
        (_decimal_ratio(current, prior) - Decimal(1)).quantize(
            DECIMAL_PLACES, rounding=ROUND_HALF_EVEN
        )
        for prior, current in pairwise(navs)
    ]


def _compound(values: Sequence[Decimal]) -> Decimal:
    total = Decimal(1)
    for value in values:
        total *= Decimal(1) + value
    return (total - Decimal(1)).quantize(DECIMAL_PLACES)


def _maximum_drawdown(navs: Sequence[int]) -> Decimal:
    peak = navs[0]
    worst = Decimal(0)
    for nav in navs:
        peak = max(peak, nav)
        if peak > 0:
            worst = max(worst, Decimal(peak - nav) / Decimal(peak))
    return worst.quantize(DECIMAL_PLACES)


def _trade_count(book: BookReplay) -> int:
    return sum(
        event.event.event_type == "fill"
        and event.event.parent_lot_id is not None
        and event.disposition == "filled"
        for transition in book.transitions
        for event in transition.events
    )


def _acceptance_rate(replay: ReplayResult) -> Decimal:
    total = 0
    accepted = 0
    for session in replay.sessions:
        key = session.isoformat()
        intents = replay.ai.decision_intents.get(key, ())
        vetoes = replay.ai.risk_vetoes.get(key, ())
        day_total = len(intents) + len(vetoes)
        day_accepted = len(intents) + sum(
            not veto.endswith(":ai_reject") for veto in vetoes
        )
        total += day_total
        accepted += day_accepted
    return Decimal(accepted) / Decimal(total) if total else Decimal(0)


def _book_metrics(
    book: BookReplay, costs_paise: Sequence[int] | None = None
) -> tuple[BookMetrics, list[Decimal]]:
    _, navs, exposures = _daily_series(book)
    if costs_paise:
        if len(costs_paise) != len(navs) - 1:
            raise EvaluationError("Model cost grid is misaligned with NAV sessions")
        cumulative = 0
        net_navs = [navs[0]]
        for nav, cost in zip(navs[1:], costs_paise, strict=True):
            cumulative += cost
            net_navs.append(nav - cumulative)
        if any(nav <= 0 for nav in net_navs):
            raise EvaluationError("Model expense exhausts the AI NAV")
        navs = net_navs
    returns = _returns(navs)
    return BookMetrics(
        book=book.book,
        compounded_return=_compound(returns),
        maximum_drawdown=_maximum_drawdown(navs),
        exposure_mean=sum(exposures, Decimal(0)) / len(exposures),
        trade_count=_trade_count(book),
        terminal_nav_paise=navs[-1],
    ), returns


def _bootstrap(
    differences: Sequence[Decimal], protocol: EvaluationProtocol
) -> BootstrapSummary:
    if len(differences) < protocol.minimum_sessions:
        raise EvaluationError("Not enough paired sessions for bootstrap")
    generator = random.Random(protocol.random_seed)
    estimates = []
    for _ in range(protocol.bootstrap_draws):
        sample = []
        while len(sample) < len(differences):
            start = generator.randrange(len(differences))
            sample.extend(
                differences[(start + offset) % len(differences)]
                for offset in range(protocol.block_size)
            )
        estimates.append(sum(sample[:len(differences)], Decimal(0)) / len(differences))
    estimates.sort()
    lower_index = max(0, math.floor((protocol.bootstrap_draws - 1) * 0.025))
    upper_index = min(
        protocol.bootstrap_draws - 1,
        math.ceil((protocol.bootstrap_draws - 1) * 0.975),
    )
    return BootstrapSummary(
        method="paired_moving_block",
        seed=protocol.random_seed,
        block_size=protocol.block_size,
        draws=protocol.bootstrap_draws,
        point_estimate=sum(differences, Decimal(0)) / len(differences),
        lower_95=estimates[lower_index],
        upper_95=estimates[upper_index],
    )


def _random_veto_difference(
    paired: Sequence[PairedReturn], protocol: EvaluationProtocol
) -> Decimal:
    target_exposure = sum((row.ai_exposure for row in paired), Decimal(0))
    generator = random.Random(protocol.random_seed)
    sampled = []
    for _ in range(protocol.bootstrap_draws):
        retained = set(range(len(paired)))
        remaining = sum((row.baseline_exposure for row in paired), Decimal(0))
        order = list(retained)
        generator.shuffle(order)
        for index in order:
            without = remaining - paired[index].baseline_exposure
            if without >= target_exposure:
                retained.remove(index)
                remaining = without
        random_return = sum(
            (paired[index].baseline_return for index in retained), Decimal(0)
        ) / Decimal(len(paired))
        ai_return = sum(
            (row.ai_net_return for row in paired), Decimal(0)
        ) / Decimal(len(paired))
        sampled.append(ai_return - random_return)
    return sum(sampled, Decimal(0)) / len(sampled)


def evaluate_replay(
    replay: ReplayResult,
    protocol: EvaluationProtocol,
    *,
    ai_cost_paise: Sequence[int] | None = None,
) -> EvaluationResult:
    """Compute paired daily economics and a preregistered, non-promotional verdict."""
    try:
        chain = assert_hash_chain(replay)
    except ReplayError as exc:
        raise EvaluationError(str(exc)) from exc
    if protocol.frozen_replay_chain != chain:
        raise EvaluationError("Evaluation protocol does not match the replay chain")
    blocking = []
    if replay.sessions[0] != protocol.starts_on or replay.sessions[-1] != protocol.ends_on:
        blocking.append("replay_dates_do_not_match_frozen_protocol")
    if (
        protocol.require_complete_liquidation
        and (replay.baseline.final_state.positions or replay.ai.final_state.positions
             or replay.baseline.final_state.receivables or replay.ai.final_state.receivables)
    ):
        blocking.append("incomplete_liquidation")
    try:
        baseline_metrics, baseline_returns = _book_metrics(replay.baseline)
        ai_metrics, ai_gross_returns = _book_metrics(replay.ai)
        matched_metrics, matched_returns = _book_metrics(replay.matched_ai)
        baseline_sessions, baseline_navs, baseline_exposures = _daily_series(replay.baseline)
        ai_sessions, ai_navs, ai_exposures = _daily_series(replay.ai)
        matched_sessions, matched_navs, _ = _daily_series(replay.matched_ai)
    except EvaluationError as exc:
        blocking.append(str(exc))
        baseline_sessions = ai_sessions = replay.sessions
        baseline_metrics = BookMetrics(
            book="baseline", compounded_return=None, maximum_drawdown=None,
            exposure_mean=None, trade_count=0, terminal_nav_paise=None,
        )
        ai_metrics = baseline_metrics.model_copy(update={"book": "ai"})
        matched_metrics = baseline_metrics.model_copy(update={"book": "matched_ai"})
        baseline_returns = ai_gross_returns = matched_returns = []
        baseline_navs = ai_navs = matched_navs = []
        baseline_exposures = ai_exposures = []
        matched_sessions = baseline_sessions
    if baseline_sessions != ai_sessions:
        blocking.append("misaligned_paired_dates")
    if len(baseline_navs) != len(ai_navs):
        blocking.append("misaligned_nav_counts")
    if baseline_sessions != matched_sessions or len(baseline_navs) != len(matched_navs):
        blocking.append("misaligned_matched_dates")
    expected_cost_days = max(0, len(ai_navs) - 1)
    costs = tuple(ai_cost_paise or (0 for _ in range(expected_cost_days)))
    if len(costs) != expected_cost_days:
        blocking.append("model_cost_grid_misaligned")
        costs = (0 for _ in range(expected_cost_days))
        costs = tuple(costs)
    ai_net_returns = ai_gross_returns
    if any(costs):
        try:
            ai_metrics, ai_net_returns = _book_metrics(replay.ai, costs)
            matched_metrics, matched_returns = _book_metrics(replay.matched_ai, costs)
        except EvaluationError as exc:
            blocking.append(str(exc))
    paired = []
    if (
        baseline_returns
        and ai_gross_returns
        and len(baseline_returns) == len(ai_gross_returns)
        and len(costs) == expected_cost_days
    ):
        for index, (baseline_return, ai_return, ai_net_return) in enumerate(
            zip(
                baseline_returns,
                ai_gross_returns,
                ai_net_returns,
                strict=True,
            )
        ):
            model_cost_return = _decimal_ratio(costs[index], ai_navs[index])
            paired.append(PairedReturn(
                session=baseline_sessions[index + 1],
                baseline_return=baseline_return,
                ai_gross_return=ai_return,
                ai_model_cost_return=model_cost_return,
                ai_net_return=ai_net_return,
                difference=ai_net_return - baseline_return,
                baseline_exposure=baseline_exposures[index + 1],
                ai_exposure=ai_exposures[index + 1],
            ))
    decisions = {
        intent.decision_id
        for intents in replay.ai.decision_intents.values()
        for intent in intents
    }
    if len(paired) + 1 < protocol.minimum_sessions:
        blocking.append("insufficient_sessions")
    if len(decisions) < protocol.minimum_distinct_decisions:
        blocking.append("insufficient_distinct_decisions")
    if min(ai_metrics.trade_count, baseline_metrics.trade_count) < protocol.minimum_closed_trades:
        blocking.append("insufficient_closed_trades")
    if not paired or blocking:
        return EvaluationResult(
            schema_version=1,
            protocol=protocol,
            protocol_hash=canonical_hash(protocol),
            replay_chain=chain,
            status="NOT_ESTIMABLE" if any(
                reason in {
                    "misaligned_paired_dates",
                    "misaligned_nav_counts",
                    "model_cost_grid_misaligned",
                    "incomplete_liquidation",
                }
                or "Required NAV" in reason
                for reason in blocking
            ) else "INCONCLUSIVE",
            blocking_reasons=tuple(sorted(blocking)),
            paired_returns=tuple(paired),
            bootstrap=None,
            baseline=baseline_metrics,
            ai=ai_metrics,
            matched_ai=matched_metrics,
            mean_daily_difference=None,
            adverse_cost_difference=None,
            random_veto_difference=None,
            matched_mean_daily_difference=None,
            direct_veto_trade_difference_paise=(
                matched_metrics.terminal_nav_paise - baseline_metrics.terminal_nav_paise
                if matched_metrics.terminal_nav_paise is not None
                and baseline_metrics.terminal_nav_paise is not None
                else None
            ),
            acceptance_rate=_acceptance_rate(replay),
            promotion_eligible=False,
        )
    differences = [row.difference for row in paired]
    bootstrap = _bootstrap(differences, protocol)
    mean_difference = bootstrap.point_estimate
    adverse_daily_cost = _decimal_ratio(protocol.adverse_cost_bps, 10_000)
    adverse = mean_difference - adverse_daily_cost
    random_veto = _random_veto_difference(paired, protocol)
    matched_differences = [
        matched_return - baseline_return
        for baseline_return, matched_return in zip(
            baseline_returns, matched_returns, strict=True
        )
    ]
    matched_mean = sum(matched_differences, Decimal(0)) / len(matched_differences)
    absolute_positive = (ai_metrics.compounded_return or Decimal(0)) > 0
    lower_positive = bootstrap.lower_95 > 0
    drawdown_ok = (
        ai_metrics.maximum_drawdown is not None
        and ai_metrics.maximum_drawdown <= protocol.maximum_drawdown
    )
    eligible = absolute_positive and lower_positive and drawdown_ok and adverse > 0
    status = (
        "POSITIVE_RESULT"
        if eligible
        else "NEGATIVE_RESULT"
        if bootstrap.upper_95 < 0
        else "INCONCLUSIVE"
    )
    return EvaluationResult(
        schema_version=1,
        protocol=protocol,
        protocol_hash=canonical_hash(protocol),
        replay_chain=chain,
        status=status,
        blocking_reasons=(),
        paired_returns=tuple(paired),
        bootstrap=bootstrap,
        baseline=baseline_metrics,
        ai=ai_metrics,
        matched_ai=matched_metrics,
        mean_daily_difference=mean_difference,
        adverse_cost_difference=adverse,
        random_veto_difference=random_veto,
        matched_mean_daily_difference=matched_mean,
        direct_veto_trade_difference_paise=(
            matched_metrics.terminal_nav_paise - baseline_metrics.terminal_nav_paise
        ),
        acceptance_rate=_acceptance_rate(replay),
        promotion_eligible=eligible,
    )


def write_evaluation(result: EvaluationResult, output_dir: Path) -> Path:
    if output_dir.exists():
        raise EvaluationError(f"Output directory already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=output_dir.parent))
    try:
        (staging / "evaluation.json").write_text(
            result.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        lines = [
            "# Swing Incremental-Value Evaluation",
            "",
            f"**Status:** `{result.status}`",
            f"**Protocol:** `{result.protocol.protocol_id}`",
            f"**Replay chain:** `{result.replay_chain}`",
            f"**Promotion eligible:** `{str(result.promotion_eligible).lower()}`",
            "",
            "| Metric | Baseline | AI |",
            "| --- | ---: | ---: |",
            (
                f"| Compounded net return | {result.baseline.compounded_return} | "
                f"{result.ai.compounded_return} |"
            ),
            (
                f"| Maximum drawdown | {result.baseline.maximum_drawdown} | "
                f"{result.ai.maximum_drawdown} |"
            ),
            (
                f"| Mean exposure | {result.baseline.exposure_mean} | "
                f"{result.ai.exposure_mean} |"
            ),
            (
                f"| Closed trades | {result.baseline.trade_count} | "
                f"{result.ai.trade_count} |"
            ),
            "",
            f"Mean paired daily AI-minus-baseline return: `{result.mean_daily_difference}`  ",
            (
                f"95% moving-block interval: "
                f"`{result.bootstrap.lower_95 if result.bootstrap else None}` "
                f"to `{result.bootstrap.upper_95 if result.bootstrap else None}`"
            ),
            (
                f"Matched-veto compounded return: "
                f"`{result.matched_ai.compounded_return if result.matched_ai else None}`"
            ),
            (
                f"Matched-veto mean daily difference: "
                f"`{result.matched_mean_daily_difference}`"
            ),
            (
                f"Direct veto terminal difference (paise): "
                f"`{result.direct_veto_trade_difference_paise}`"
            ),
            "",
        ]
        if result.blocking_reasons:
            lines.extend(["## Blocking reasons", ""])
            lines.extend(f"- {reason}" for reason in result.blocking_reasons)
        lines.extend([
            "",
            "> This software check does not establish edge or authorize paper trading.",
            "",
        ])
        report = "\n".join(lines)
        (staging / "report.md").write_text(report, encoding="utf-8")
        hashes = {
            name: hashlib.sha256((staging / name).read_bytes()).hexdigest()
            for name in ("evaluation.json", "report.md")
        }
        (staging / "manifest.json").write_text(
            json.dumps({
                "schema_version": 1,
                "status": result.status,
                "protocol_hash": result.protocol_hash,
                "replay_chain": result.replay_chain,
                "output_hashes": hashes,
            }, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        staging.replace(output_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return output_dir / "report.md"
