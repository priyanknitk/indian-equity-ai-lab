"""Gated, offline-only supervised paper-operation publication."""

import hashlib
import json
import shutil
import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from indian_equity_ai.swing.contracts import (
    EvaluationResult,
    PaperApproval,
    PaperRun,
    ReplayFixture,
    ReplayResult,
    canonical_hash,
)
from indian_equity_ai.swing.runner import load_replay_fixture, replay_fixture


class PaperOperationError(RuntimeError):
    """Raised when an approval, reconciliation, or paper-state gate blocks."""


def _load(path: Path, model, label: str):
    try:
        return model.model_validate_json(path.read_bytes())
    except (OSError, ValidationError, ValueError) as exc:
        raise PaperOperationError(f"Cannot load {label} {path}: {exc}") from exc


def _session_directory(root: Path, as_of: date) -> Path:
    return root / "paper" / as_of.isoformat()


def _verify_run_manifest(directory: Path) -> PaperRun:
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for name, expected in manifest["output_hashes"].items():
        actual = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        if actual != expected:
            raise PaperOperationError(f"Corrupt paper output hash: {name}")
    run = _load(directory / "paper-run.json", PaperRun, "paper run")
    if canonical_hash(run) != manifest.get("paper_run_hash"):
        raise PaperOperationError("Paper run manifest hash does not match its content")
    return run


def latest_paper_run(root: Path) -> PaperRun | None:
    sessions = sorted(
        (path for path in (root / "paper").glob("????-??-??") if path.is_dir()),
        key=lambda path: path.name,
    )
    return _verify_run_manifest(sessions[-1]) if sessions else None


def validate_paper_gates(
    fixture: ReplayFixture,
    evaluation_path: Path,
    protocol_path: Path,
    approval_path: Path,
    as_of: date,
) -> tuple[EvaluationResult, PaperApproval]:
    evaluation = _load(evaluation_path, EvaluationResult, "evaluation")
    approval = _load(approval_path, PaperApproval, "paper approval")
    protocol = _load(protocol_path, evaluation.protocol.__class__, "evaluation protocol")
    if canonical_hash(protocol) != evaluation.protocol_hash:
        raise PaperOperationError("Evaluation protocol hash does not match the result")
    if evaluation.status != "POSITIVE_RESULT" or not evaluation.promotion_eligible:
        raise PaperOperationError("ST-06 did not authorize a positive paper promotion")
    if evaluation.replay_chain != protocol.frozen_replay_chain:
        raise PaperOperationError("Evaluation and protocol replay chains differ")
    if fixture.protocol_id != protocol.protocol_id:
        raise PaperOperationError("Paper fixture and approved protocol differ")
    if approval.mode != "paper":
        raise PaperOperationError("Approval is not for paper mode")
    if approval.protocol_hash != canonical_hash(protocol):
        raise PaperOperationError("Approval protocol hash does not match")
    if approval.evaluation_hash != canonical_hash(evaluation):
        raise PaperOperationError("Approval evaluation hash does not match")
    if approval.replay_chain != evaluation.replay_chain:
        raise PaperOperationError("Approval replay chain does not match evaluation")
    if as_of < approval.approved_on:
        raise PaperOperationError("Paper approval is not yet effective")
    if approval.expires_on is not None and as_of > approval.expires_on:
        raise PaperOperationError("Paper approval has expired")
    return evaluation, approval


def _prefix_fixture(fixture: ReplayFixture, as_of: date) -> ReplayFixture:
    positions = [index for index, row in enumerate(fixture.sessions) if row.session == as_of]
    if len(positions) != 1:
        raise PaperOperationError(f"Paper fixture must contain exactly one session for {as_of}")
    prefix = tuple(fixture.sessions[:positions[0] + 1])
    return fixture.model_copy(update={"sessions": prefix})


def _check_previous(
    root: Path, current: ReplayResult, as_of: date
) -> tuple[PaperRun | None, str | None]:
    previous = latest_paper_run(root)
    if previous is None:
        if _session_directory(root, as_of).exists():
            raise PaperOperationError("Paper destination exists without a valid prior run")
        return None, None
    if previous.as_of >= as_of:
        raise PaperOperationError("Paper session is not strictly later than the prior run")
    if len(previous.replay.sessions) + 1 != len(current.sessions):
        raise PaperOperationError("Paper run skipped or repeated an exchange session")
    for book_name in ("baseline", "ai"):
        prior_book = getattr(previous.replay, book_name)
        current_book = getattr(current, book_name)
        if prior_book.final_state.model_dump() != current_book.transitions[
            len(previous.replay.sessions) - 1
        ].state.model_dump():
            raise PaperOperationError(
                f"Reconciliation mismatch for {book_name} book at {previous.as_of}"
            )
    return previous, previous.paper_chain


def run_paper_day(
    fixture_path: Path,
    evaluation_path: Path,
    protocol_path: Path,
    approval_path: Path,
    root: Path,
    as_of: date,
) -> PaperRun:
    """Publish one complete offline paper session after all supervised gates."""
    lock = root / ".writer.lock"
    root.mkdir(parents=True, exist_ok=True)
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise PaperOperationError(
            "Another writer is active or a stale lock remains; inspect and recover manually"
        ) from exc
    try:
        fixture = load_replay_fixture(fixture_path)
        evaluation, approval = validate_paper_gates(
            fixture, evaluation_path, protocol_path, approval_path, as_of
        )
        full_replay = replay_fixture(fixture)
        if full_replay.state_hashes["chain"] != evaluation.replay_chain:
            raise PaperOperationError(
                "Paper fixture differs from the ST-06 approved replay chain"
            )
        current = replay_fixture(_prefix_fixture(fixture, as_of))
        _, previous_chain = _check_previous(root, current, as_of)
        exceptions = ()
        paused = approval.manual_entry_pause_required
        if paused:
            exceptions = (
                "MANUAL_ENTRY_PAUSE: reconcile and authorize entries outside this command",
            )
        paper_chain = hashlib.sha256(
            json.dumps({
                "previous": previous_chain,
                "replay_chain": current.state_hashes["chain"],
                "as_of": as_of.isoformat(),
            }, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        outstanding = sum(
            position.due_session <= as_of
            for book in (current.baseline, current.ai)
            for position in book.final_state.positions
        )
        run = PaperRun(
            schema_version=1,
            approval_id=approval.approval_id,
            as_of=as_of,
            mode="paper",
            replay=current,
            evaluation_hash=canonical_hash(evaluation),
            protocol_hash=evaluation.protocol_hash,
            previous_paper_chain=previous_chain,
            paper_chain=paper_chain,
            last_complete_session=as_of,
            outstanding_exit_count=outstanding,
            model_spend_usd=Decimal(0),
            run_status="PAPER_PAUSED" if paused else "PAPER_COMPLETE",
            exceptions=exceptions,
        )
        output = _session_directory(root, as_of)
        if output.exists():
            raise PaperOperationError(f"Paper session already exists: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{as_of}.", dir=output.parent))
        try:
            run_bytes = run.model_dump_json(indent=2).encode()
            (staging / "paper-run.json").write_bytes(run_bytes + b"\n")
            (staging / "report.md").write_text(
                render_paper_status(run), encoding="utf-8"
            )
            outputs = {
                name: hashlib.sha256((staging / name).read_bytes()).hexdigest()
                for name in ("paper-run.json", "report.md")
            }
            (staging / "manifest.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "as_of": as_of.isoformat(),
                    "paper_chain": paper_chain,
                    "paper_run_hash": canonical_hash(run),
                    "output_hashes": outputs,
                    "published_at": datetime.now(UTC).isoformat(),
                }, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            staging.replace(output)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return run
    finally:
        try:
            lock.rmdir()
        except OSError:
            pass


def render_paper_status(run: PaperRun) -> str:
    return "\n".join([
        "# Supervised Swing Paper Status",
        "",
        f"**Status:** `{run.run_status}`",
        f"**Last complete session:** `{run.last_complete_session}`",
        f"**Approval:** `{run.approval_id}`",
        f"**Paper chain:** `{run.paper_chain}`",
        f"**Outstanding exits:** {run.outstanding_exit_count}",
        f"**Model spend (USD):** {run.model_spend_usd}",
        "",
        "## Recovery",
        "",
        "- Keep the service paused on any reconciliation mismatch.",
        "- Restore the last hash-verified paper-run directory.",
        "- Replay the same recorded fixture and verify the state hash before resuming.",
        "- Never create broker credentials or enable order routing from this command.",
        "",
        *(["## Exceptions", "", *(f"- {value}" for value in run.exceptions)]
          if run.exceptions else []),
    ])
