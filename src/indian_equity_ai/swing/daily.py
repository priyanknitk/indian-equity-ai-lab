"""Pure daily decision assembly and deterministic report rendering."""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from indian_equity_ai.swing.contracts import (
    Candidate,
    DailyReport,
    DemoInput,
    Holding,
    PriorDecision,
    RankedReview,
    Review,
    Snapshot,
    canonical_hash,
)


class DemoInputError(RuntimeError):
    """Raised when a demo fixture cannot produce a valid report."""


class ScriptedReviewer:
    """Lookup-only reviewer that never invents or modifies decisions."""

    def __init__(self, reviews: Sequence[Review], snapshot: Snapshot) -> None:
        self._reviews = {review.candidate_id: review for review in reviews}
        self._snapshot_id = snapshot.snapshot_id
        if len(self._reviews) != len(reviews):
            raise DemoInputError("Scripted reviewer contains duplicate candidate decisions")

    def review(self, candidate: Candidate) -> Review:
        if candidate.snapshot_id != self._snapshot_id:
            raise DemoInputError(
                f"Candidate {candidate.candidate_id} belongs to another snapshot"
            )
        try:
            review = self._reviews[candidate.candidate_id]
        except KeyError as exc:
            raise DemoInputError(f"Missing scripted review for {candidate.candidate_id}") from exc
        if set(review.packet_ids) - set(candidate.evidence_ids):
            raise DemoInputError(
                f"Review {review.decision_id} cites evidence outside its candidate packet"
            )
        return review


def load_demo_input(path: Path) -> DemoInput:
    """Load a strict versioned fixture without substituting defaults."""
    try:
        return DemoInput.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError) as exc:
        raise DemoInputError(f"Cannot load swing demo fixture {path}: {exc}") from exc


def build_daily_report(
    snapshot: Snapshot,
    next_session: date,
    candidates: Sequence[Candidate],
    reviews: Mapping[str, Review],
    holdings: Sequence[Holding],
    prior_decisions: Sequence[PriorDecision],
) -> DailyReport:
    """Build one report using only supplied observations and decisions."""
    if next_session <= snapshot.session:
        raise DemoInputError("next_session must follow the decision session")
    if len({candidate.candidate_id for candidate in candidates}) != len(candidates):
        raise DemoInputError("Candidate IDs must be unique")
    if len({candidate.rank for candidate in candidates}) != len(candidates):
        raise DemoInputError("Candidate ranks must be unique")
    if set(reviews) != {candidate.candidate_id for candidate in candidates}:
        raise DemoInputError("Scripted reviews must match the supplied candidates exactly")
    if len({holding.position_id for holding in holdings}) != len(holdings):
        raise DemoInputError("Holding IDs must be unique")
    if any(holding.entry_session > snapshot.session for holding in holdings):
        raise DemoInputError("Holding entry session cannot be after the decision session")

    reviewer = ScriptedReviewer(tuple(reviews.values()), snapshot)
    ranked_reviews = tuple(
        RankedReview(rank=candidate.rank, candidate=candidate, review=reviewer.review(candidate))
        for candidate in sorted(candidates, key=lambda row: (row.rank, row.identity.isin))
    )
    due_exits = tuple(
        sorted(
            (holding for holding in holdings if holding.due_exit_session <= next_session),
            key=lambda holding: holding.position_id,
        )
    )
    decision_hashes = {
        ranked.review.decision_id: canonical_hash(ranked.review) for ranked in ranked_reviews
    }
    counts = Counter(review.review.action for review in ranked_reviews)
    exceptions = ()
    if snapshot.evidence_status != "complete" or snapshot.rejection_reasons:
        exceptions = (
            "SNAPSHOT_INCOMPLETE: review remains diagnostic and new entries are blocked",
        )
    return DailyReport(
        schema_version=1,
        run_status="BLOCKED" if exceptions else "DEMO_SCRIPTED",
        decision_session=snapshot.session,
        next_session=next_session,
        snapshot_id=snapshot.snapshot_id,
        coverage_funnel={
            "shortlisted": len(candidates),
            "reviewed": len(ranked_reviews),
            "accepted": counts["accept"],
            "rejected": counts["reject"],
            "prior_positions": len(holdings),
            "due_exits": len(due_exits),
        },
        held_positions=tuple(sorted(holdings, key=lambda holding: holding.position_id)),
        due_exits=due_exits,
        ranked_reviews=ranked_reviews,
        prior_decisions=tuple(
            sorted(prior_decisions, key=lambda decision: decision.decision_id)
        ),
        risk_vetoes=(),
        intents=(),
        events=(),
        exceptions=exceptions,
        next_actions=(
            "Review and independently authorize every accepted candidate at the next session.",
            "Reconcile mandatory exits before considering new entries.",
            "Do not treat this scripted report as a fill, return, or trading instruction.",
        ),
        decision_hashes=decision_hashes,
    )


def build_demo_report(demo: DemoInput) -> DailyReport:
    """Join a scripted fixture through the same pure report builder."""
    reviews = {review.candidate_id: review for review in demo.reviews}
    if len(reviews) != len(demo.reviews):
        raise DemoInputError("Scripted fixture contains duplicate candidate decisions")
    return build_daily_report(
        demo.snapshot,
        demo.next_session,
        demo.candidates,
        reviews,
        demo.holdings,
        demo.prior_decisions,
    )


def render_daily_report(report: DailyReport) -> str:
    """Render a stable operator journal without performance claims."""
    lines = [
        "# DEMO / SCRIPTED - Swing Daily Report",
        "",
        f"**Status:** `{report.run_status}`",
        f"**Decision session:** `{report.decision_session}`",
        f"**Next actual session:** `{report.next_session}`",
        f"**Snapshot:** `{report.snapshot_id}`",
        "",
        "> This fixture contains no modeled fills and no performance estimate.",
        "",
        "## Coverage",
        "",
        "| Stage | Count |",
        "| --- | ---: |",
    ]
    lines.extend(
        f"| {name} | {count} |" for name, count in report.coverage_funnel.items()
    )
    lines.extend(["", "## Ranked reviews", ""])
    if report.ranked_reviews:
        lines.extend([
            "| Rank | Symbol | Action | Reasons | Thesis | Invalidation | Decision hash |",
            "| ---: | --- | --- | --- | --- | --- | --- |",
        ])
        for ranked in report.ranked_reviews:
            review = ranked.review
            lines.append(
                f"| {ranked.rank} | {ranked.candidate.identity.symbol} | "
                f"**{review.action.upper()}** | {', '.join(review.reason_codes)} | "
                f"{review.thesis} | {review.invalidation} | "
                f"`{report.decision_hashes[review.decision_id][:12]}` |"
            )
    else:
        lines.append("No candidates were supplied.")
    lines.extend(["", "## Holdings and due exits", ""])
    if report.held_positions:
        for holding in report.held_positions:
            marker = " **DUE EXIT**" if holding in report.due_exits else ""
            lines.append(
                f"- `{holding.position_id}`: {holding.quantity} "
                f"{holding.identity.symbol}; entry `{holding.entry_session}`, "
                f"due `{holding.due_exit_session}`; mark `{holding.mark_status}`.{marker}"
            )
    else:
        lines.append("No prior positions.")
    lines.extend(["", "## Prior decision review", ""])
    if report.prior_decisions:
        for decision in report.prior_decisions:
            lines.append(
                f"- `{decision.decision_id}` from `{decision.review_session}`: "
                f"{decision.original_action.upper()} -> `{decision.status}`. {decision.note}"
            )
    else:
        lines.append("No prior decisions to review.")
    lines.extend(["", "## Next actions", ""])
    lines.extend(f"- {action}" for action in report.next_actions)
    if report.exceptions:
        lines.extend(["", "## Exceptions", ""])
        lines.extend(f"- {exception}" for exception in report.exceptions)
    lines.extend([
        "",
        "## Boundaries",
        "",
        "- No broker, fill, price path, or performance simulator was used.",
        "- Missing execution evidence is not a successful empty signal.",
        "",
    ])
    return "\n".join(lines)
