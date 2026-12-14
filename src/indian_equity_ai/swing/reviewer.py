"""Strict offline review of scanner packets with no implicit model calls."""

import hashlib
import json
import re
import shutil
import tempfile
import time
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Protocol

import polars as pl
from pydantic import Field, ValidationError

from indian_equity_ai.swing.contracts import (
    Candidate,
    Digest,
    Identity,
    ModelMetadata,
    Review,
    ReviewBudget,
    ReviewFailure,
    ReviewPacket,
    ReviewResult,
    ReviewTelemetry,
    StrictRecord,
    canonical_hash,
)

KNOWN_REASON_CODES = {
    "RANGE_BREAK_CONFIRMED",
    "WEAK_BREAKOUT_DISTANCE",
    "INSUFFICIENT_PRICE_CONTEXT",
    "UNSUPPORTED_EVIDENCE",
    "DATA_QUALITY_CONCERN",
    "OTHER_SCRIPTED_REASON",
}
NUMERIC_ORDER = re.compile(
    r"\b(?:buy|sell|order|quantity|shares?|size)\b[^\n.]{0,30}\b\d+\b",
    re.IGNORECASE,
)


class AdapterResponse(StrictRecord):
    raw_response: str
    latency_ms: Annotated[int, Field(ge=0)]
    estimated_cost_usd: Annotated[Decimal, Field(ge=0)]
    input_tokens: Annotated[int, Field(ge=0)] = 0
    output_tokens: Annotated[int, Field(ge=0)] = 0


class ReviewerError(RuntimeError):
    """Raised when an adapter cannot complete a review request."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


class ReviewAdapter(Protocol):
    """One review attempt. Implementations are supplied explicitly by callers."""

    name: str

    def review(self, packet: ReviewPacket, cache_key: str, timeout_seconds: int) -> AdapterResponse:
        """Return one structured JSON response for the packet."""


class RecordedEntry(StrictRecord):
    cache_key: Digest
    raw_response: str
    latency_ms: int
    estimated_cost_usd: Decimal
    input_tokens: Annotated[int, Field(ge=0)] = 0
    output_tokens: Annotated[int, Field(ge=0)] = 0


class RecordedReviewer:
    """Replay exact recorded responses and never contact a network service."""

    name = "recorded"

    def __init__(self, path: Path) -> None:
        self._path = path
        entries = []
        for line_number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if not line.strip():
                continue
            try:
                entries.append(RecordedEntry.model_validate_json(line))
            except ValidationError as exc:
                raise ReviewerError(
                    f"Invalid recorded review at line {line_number}: {exc}"
                ) from exc
        self._entries = {entry.cache_key: entry for entry in entries}
        if len(self._entries) != len(entries):
            raise ReviewerError("Recorded review cache contains duplicate cache keys")

    def review(
        self, packet: ReviewPacket, cache_key: str, timeout_seconds: int
    ) -> AdapterResponse:
        del packet, timeout_seconds
        try:
            entry = self._entries[cache_key]
        except KeyError as exc:
            raise ReviewerError(f"Recorded cache miss for {cache_key}") from exc
        return AdapterResponse(
            raw_response=entry.raw_response,
            latency_ms=entry.latency_ms,
            estimated_cost_usd=entry.estimated_cost_usd,
            input_tokens=entry.input_tokens,
            output_tokens=entry.output_tokens,
        )


class ScriptedReviewer:
    """Return supplied reviews through the same validation and failure path."""

    name = "scripted"

    def __init__(self, reviews: Sequence[Review]) -> None:
        self._reviews = {review.candidate_id: review for review in reviews}
        if len(self._reviews) != len(reviews):
            raise ReviewerError("Scripted reviewer contains duplicate candidate decisions")

    def review(
        self, packet: ReviewPacket, cache_key: str, timeout_seconds: int
    ) -> AdapterResponse:
        del cache_key, timeout_seconds
        try:
            review = self._reviews[packet.candidate.candidate_id]
        except KeyError as exc:
            raise ReviewerError(
                f"Missing scripted review for {packet.candidate.candidate_id}"
            ) from exc
        return AdapterResponse(
            raw_response=review.model_dump_json(),
            latency_ms=0,
            estimated_cost_usd=Decimal(0),
        )


def recorded_model_metadata(model_revision: str, prompt_revision: str) -> ModelMetadata:
    """Construct the exact caller metadata used by the recorded CLI adapter."""
    return ModelMetadata(
        provider="recorded",
        model_revision=model_revision,
        prompt_revision=prompt_revision,
        decoding="recorded-cache-exact-v1",
        data_rights="offline-local-fixture-only",
        permitted_fields=(
            "candidate_id",
            "identity",
            "breakout_summary",
            "trailing_adjusted_closes_paise",
            "evidence_ids",
        ),
    )


def packet_cache_key(packet: ReviewPacket, metadata: ModelMetadata) -> str:
    payload = {
        "packet": packet.model_dump(mode="json"),
        "model": metadata.model_dump(mode="json"),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_packet(candidate: Candidate, prompt_revision: str) -> ReviewPacket:
    candidate_hash = canonical_hash(candidate)
    trailing = candidate.trailing_adjusted_closes_paise
    facts = [
        f"1. Snapshot: {candidate.snapshot_id}.",
        (
            f"2. Exact identity: {candidate.identity.exchange}/"
            f"{candidate.identity.segment}/{candidate.identity.isin}/"
            f"{candidate.identity.series}; symbol={candidate.identity.symbol}; "
            f"instrument={candidate.identity.exchange_instrument_id}."
        ),
        f"3. Rank: {candidate.rank}.",
        f"4. Prior 20-session adjusted high: {candidate.prior_range_high_paise} paise.",
        f"5. Current raw reference close: {candidate.raw_reference_close_paise} paise.",
        f"6. Current adjusted close: {candidate.adjusted_close_paise} paise.",
        f"7. Breakout score: {candidate.breakout_score}.",
        f"8. Mean prior-session turnover: {candidate.trailing_turnover_inr} INR.",
        "9. Trailing adjusted closes, oldest to newest: "
        + ", ".join(str(value) for value in trailing)
        + " paise.",
        "10. Supporting evidence IDs: " + ", ".join(candidate.evidence_ids) + ".",
    ]
    return ReviewPacket(
        schema_version=1,
        packet_id=f"packet-{candidate_hash[:24]}",
        snapshot_id=candidate.snapshot_id,
        candidate_hash=candidate_hash,
        prompt_revision=prompt_revision,
        candidate=candidate,
        facts=tuple(facts),
    )


def _validate_review(
    raw_response: str,
    packet: ReviewPacket,
    metadata: ModelMetadata,
) -> Review:
    try:
        review = Review.model_validate_json(raw_response)
    except ValidationError as exc:
        raise ReviewerError(f"Malformed review JSON: {exc}") from exc
    if review.candidate_id != packet.candidate.candidate_id:
        raise ReviewerError("Review candidate ID does not match the requested packet")
    if review.packet_ids != (packet.packet_id,):
        raise ReviewerError("Review packet IDs do not exactly match the supplied packet")
    if review.reviewer_revision != metadata.model_revision:
        raise ReviewerError("Review model revision does not match caller-supplied metadata")
    unknown = set(review.reason_codes) - KNOWN_REASON_CODES
    if unknown:
        raise ReviewerError(f"Review contains unknown reason codes: {sorted(unknown)}")
    if NUMERIC_ORDER.search(review.thesis) or NUMERIC_ORDER.search(review.invalidation):
        raise ReviewerError("Review contains a numeric order or position-sizing instruction")
    return review


def review_candidates(
    candidates: Sequence[Candidate],
    adapter: ReviewAdapter,
    metadata: ModelMetadata,
    budget: ReviewBudget | None = None,
    snapshot_id: str | None = None,
) -> ReviewResult:
    """Review every candidate or suppress the entire AI result on any failure."""
    selected_budget = budget or ReviewBudget()
    if not candidates:
        return ReviewResult(
            schema_version=1,
            snapshot_id=snapshot_id or "no-candidates",
            model=metadata,
            run_status="REVIEWS_VALIDATED",
            reviews=(),
            failures=(),
            telemetry=(),
            accepted=0,
            rejected=0,
        )
    snapshot_ids = {candidate.snapshot_id for candidate in candidates}
    if len(snapshot_ids) != 1:
        raise ReviewerError("Candidates must belong to one snapshot")
    if len({candidate.candidate_id for candidate in candidates}) != len(candidates):
        raise ReviewerError("Candidate IDs must be unique")
    packets = [
        build_packet(candidate, metadata.prompt_revision)
        for candidate in sorted(candidates, key=lambda row: (row.rank, row.candidate_id))
    ]
    reviews = []
    telemetry = []
    failures = []
    cache: dict[str, Review] = {}
    calls = 0
    spent = Decimal(0)
    for packet in packets:
        key = packet_cache_key(packet, metadata)
        if key in cache:
            review = cache[key]
            telemetry.append(ReviewTelemetry(
                candidate_id=packet.candidate.candidate_id,
                cache_key=key,
                cache_hit=True,
                attempts=1,
                latency_ms=0,
                estimated_cost_usd=Decimal(0),
                input_tokens=0,
                output_tokens=0,
            ))
            reviews.append(review)
            continue
        attempts = 0
        while True:
            if calls >= selected_budget.maximum_calls:
                failures.append(ReviewFailure(
                    candidate_id=packet.candidate.candidate_id,
                    cache_key=key,
                    reason="Review call budget exhausted before all candidates completed",
                    attempts=max(1, attempts),
                    transient=False,
                ))
                break
            attempts += 1
            calls += 1
            started = time.monotonic()
            try:
                response = adapter.review(packet, key, selected_budget.timeout_seconds)
                elapsed = round((time.monotonic() - started) * 1000)
                review = _validate_review(response.raw_response, packet, metadata)
            except (ReviewerError, ValidationError, ValueError) as exc:
                transient = exc.transient if isinstance(exc, ReviewerError) else False
                if transient and attempts <= selected_budget.maximum_retries:
                    continue
                failures.append(ReviewFailure(
                    candidate_id=packet.candidate.candidate_id,
                    cache_key=key,
                    reason=str(exc),
                    attempts=attempts,
                    transient=transient,
                ))
                break
            spent += response.estimated_cost_usd
            latency_ms = response.latency_ms if response.latency_ms >= 0 else elapsed
            telemetry.append(ReviewTelemetry(
                candidate_id=packet.candidate.candidate_id,
                cache_key=key,
                cache_hit=False,
                attempts=attempts,
                latency_ms=latency_ms,
                estimated_cost_usd=response.estimated_cost_usd,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
            ))
            if spent > selected_budget.maximum_cost_usd:
                failures.append(ReviewFailure(
                    candidate_id=packet.candidate.candidate_id,
                    cache_key=key,
                    reason="Review cost budget exhausted",
                    attempts=attempts,
                    transient=False,
                ))
                break
            cache[key] = review
            reviews.append(review)
            break
        if failures:
            break
    status = "DEGRADED_NO_AI_ENTRIES" if failures else "REVIEWS_VALIDATED"
    if failures:
        reviews = []
    return ReviewResult(
        schema_version=1,
        snapshot_id=packets[0].snapshot_id,
        model=metadata,
        run_status=status,
        reviews=tuple(reviews),
        failures=tuple(failures),
        telemetry=tuple(telemetry),
        accepted=sum(review.action == "accept" for review in reviews),
        rejected=sum(review.action == "reject" for review in reviews),
    )


def load_scan_candidates(snapshot_dir: Path) -> tuple[str, tuple[Candidate, ...]]:
    """Read and hash-check a scanner bundle before reviewing it."""
    manifest = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
    for name, expected in manifest.get("output_hashes", {}).items():
        actual = hashlib.sha256((snapshot_dir / name).read_bytes()).hexdigest()
        if actual != expected:
            raise ReviewerError(f"Scanner bundle hash mismatch: {name}")
    snapshots = pl.read_parquet(snapshot_dir / "snapshot.parquet").to_dicts()
    rows = pl.read_parquet(snapshot_dir / "candidates.parquet").to_dicts()
    if len(snapshots) != 1:
        raise ReviewerError("Scanner bundle must contain exactly one snapshot")
    snapshot_id = str(snapshots[0]["snapshot_id"])
    candidates = []
    for row in rows:
        candidates.append(Candidate.model_validate({
            "candidate_id": row["candidate_id"],
            "snapshot_id": row["snapshot_id"],
            "identity": Identity.model_validate({
                "exchange": row["exchange"],
                "segment": row["segment"],
                "isin": row["isin"],
                "series": row["series"],
                "symbol": row["symbol"],
                "exchange_instrument_id": row["exchange_instrument_id"],
            }),
            "prior_range_high_paise": row["prior_range_high_paise"],
            "raw_reference_close_paise": row["raw_reference_close_paise"],
            "adjusted_close_paise": row["adjusted_close_paise"],
            "trailing_adjusted_closes_paise": tuple(json.loads(
                row["trailing_adjusted_closes_paise"]
            )),
            "breakout_score": Decimal(str(row["breakout_score"])),
            "trailing_turnover_inr": row["trailing_turnover_inr"],
            "rank": row["rank"],
            "evidence_ids": tuple(json.loads(row["evidence_ids"])),
        }))
    if any(candidate.snapshot_id != snapshot_id for candidate in candidates):
        raise ReviewerError("Candidate snapshot ID does not match scanner snapshot")
    return snapshot_id, tuple(candidates)


def write_review_result(result: ReviewResult, output_dir: Path) -> Path:
    """Publish validated reviews and degradation evidence atomically."""
    if output_dir.exists():
        raise FileExistsError(f"Output directory already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=output_dir.parent))
    try:
        review_lines = [
            review.model_dump_json() + "\n" for review in result.reviews
        ]
        (staging / "reviews.jsonl").write_text(
            "".join(review_lines), encoding="utf-8"
        )
        (staging / "result.json").write_text(
            result.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        report_lines = [
            "# Swing AI Review",
            "",
            f"**Status:** `{result.run_status}`",
            f"**Snapshot:** `{result.snapshot_id}`",
            f"**Model:** `{result.model.provider}/{result.model.model_revision}`",
            (
                f"**Prompt/schema:** `{result.model.prompt_revision}/"
                f"{result.model.schema_revision}`"
            ),
            "",
            (
                f"Accepted: {result.accepted}; rejected: {result.rejected}; "
                f"failures: {len(result.failures)}"
            ),
            "",
        ]
        if result.reviews:
            report_lines.extend(["## Validated reviews", ""])
            for review in result.reviews:
                report_lines.append(
                    f"- `{review.candidate_id}`: **{review.action.upper()}** "
                    f"({', '.join(review.reason_codes)})"
                )
        if result.failures:
            report_lines.extend([
                "## Degradation",
                "",
                "No AI entries may be emitted for this session.",
                "",
            ])
            for failure in result.failures:
                report_lines.append(
                    f"- `{failure.candidate_id}`: {failure.reason}"
                )
        report_lines.extend([
            "",
            "> Structural validity does not establish factual quality or incremental returns.",
            "",
        ])
        (staging / "report.md").write_text("\n".join(report_lines), encoding="utf-8")
        hashes = {
            name: hashlib.sha256((staging / name).read_bytes()).hexdigest()
            for name in ("reviews.jsonl", "result.json", "report.md")
        }
        (staging / "manifest.json").write_text(
            json.dumps({
                "schema_version": 1,
                "status": result.run_status,
                "snapshot_id": result.snapshot_id,
                "output_hashes": hashes,
            }, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        staging.replace(output_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return output_dir / "report.md"
