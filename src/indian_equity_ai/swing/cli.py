"""Typer commands for the offline swing demo."""

import csv
import hashlib
import json
import shutil
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import typer
from polars.exceptions import PolarsError

from indian_equity_ai.swing.contracts import ReviewBudget
from indian_equity_ai.swing.daily import (
    DemoInputError,
    build_demo_report,
    load_demo_input,
    render_daily_report,
)
from indian_equity_ai.swing.evaluate import (
    EvaluationError,
    evaluate_replay,
    load_protocol,
    load_replay_result,
    write_evaluation,
)
from indian_equity_ai.swing.paper import (
    PaperOperationError,
    latest_paper_run,
    render_paper_status,
    run_paper_day,
)
from indian_equity_ai.swing.replay_io import write_replay_result
from indian_equity_ai.swing.reviewer import (
    RecordedReviewer,
    ReviewerError,
    load_scan_candidates,
    recorded_model_metadata,
    review_candidates,
    write_review_result,
)
from indian_equity_ai.swing.runner import ReplayError, load_replay_fixture, replay_fixture
from indian_equity_ai.swing.scanner import scan_as_of, write_scan_result
from indian_equity_ai.swing.snapshot import SnapshotBlocked

app = typer.Typer(help="Offline swing decision demonstrations and validation.")
DEFAULT_FIXTURE = Path(__file__).with_name("fixtures") / "demo.json"
OUTPUT_DIR_OPTION = typer.Option(..., "--output-dir", help="New completed demo directory")
FIXTURE_OPTION = typer.Option(
    DEFAULT_FIXTURE,
    "--fixture",
    help="Strict synthetic demo fixture; defaults to the packaged fixture",
)
DATA_DIR_OPTION = typer.Option(Path("data/raw"), "--data-dir")
STATUS_OPTION = typer.Option(
    Path("data/reference/nse_mii_security_status_observations.csv"),
    "--status-observations",
)
CALENDAR_OPTION = typer.Option(..., "--calendar-file")
EVIDENCE_OPTION = typer.Option(..., "--evidence-file")
CLASS_OPTION = typer.Option(..., "--instrument-class-file")
ACTIONS_OPTION = typer.Option(Path("data/reference/corporate_actions.csv"), "--actions-file")
RESOLUTIONS_OPTION = typer.Option(
    Path("data/corporate_action_identity_audit/resolutions.csv"),
    "--resolutions-file",
)
SCAN_OUTPUT_OPTION = typer.Option(..., "--output-dir")
AS_OF_OPTION = typer.Option(..., "--as-of", help="After-close NSE decision session")
PROSPECTIVE_OPTION = typer.Option(
    False,
    "--prospective",
    help="Require local capture receipts rather than historical publication proof",
)
REPLAY_FIXTURE_OPTION = typer.Option(..., "--fixture")
REPLAY_OUTPUT_OPTION = typer.Option(..., "--output-dir")
REPLAY_REVIEWER_OPTION = typer.Option(
    "recorded",
    "--reviewer",
    help="Offline fixture-backed reviewer; only 'recorded' is accepted",
)
EVALUATE_REPLAY_OPTION = typer.Option(..., "--replay", help="Completed replay.json")
EVALUATE_PROTOCOL_OPTION = typer.Option(
    ..., "--protocol", help="Frozen JSON evaluation protocol"
)
EVALUATE_OUTPUT_OPTION = typer.Option(..., "--output-dir")
MODEL_COSTS_OPTION = typer.Option(
    None, "--model-costs", help="JSON integer paise cost grid aligned to paired days"
)
REVIEWER_OPTION = typer.Option(
    "recorded",
    "--reviewer",
    help="Offline reviewer adapter; only 'recorded' is enabled by the CLI",
)
RECORDED_OPTION = typer.Option(..., "--recorded", help="Versioned JSONL review cache")
SNAPSHOT_OPTION = typer.Option(..., "--snapshot", help="Completed swing scan directory")
REVIEW_OUTPUT_OPTION = typer.Option(..., "--output-dir")
MODEL_REVISION_OPTION = typer.Option(
    "recorded-v1", "--model-revision", help="Caller-supplied model revision"
)
PROMPT_REVISION_OPTION = typer.Option(
    "swing-review-prompt-v1",
    "--prompt-revision",
    help="Versioned prompt contract revision",
)
MAX_CALLS_OPTION = typer.Option(100, "--max-calls")
MAX_COST_OPTION = typer.Option(1.0, "--max-cost-usd")
TIMEOUT_OPTION = typer.Option(30, "--timeout-seconds")
PAPER_MODE_OPTION = typer.Option(..., "--mode")
PAPER_AS_OF_OPTION = typer.Option(..., "--as-of")
PAPER_FIXTURE_OPTION = typer.Option(..., "--fixture")
PAPER_EVALUATION_OPTION = typer.Option(..., "--evaluation")
PAPER_PROTOCOL_OPTION = typer.Option(..., "--protocol")
PAPER_APPROVAL_OPTION = typer.Option(..., "--approval")
PAPER_ROOT_OPTION = typer.Option(Path("data/processed/swing/paper"), "--state-dir")


@app.command("demo")
def demo(
    output_dir: Path = OUTPUT_DIR_OPTION,
    fixture: Path = FIXTURE_OPTION,
) -> None:
    """Write one deterministic, scripted report without market or model access."""
    if output_dir.exists():
        typer.echo(f"Output directory already exists: {output_dir}", err=True)
        raise typer.Exit(code=1)
    try:
        demo_input = load_demo_input(fixture)
        report = build_demo_report(demo_input)
        report_text = render_daily_report(report)
        fixture_hash = hashlib.sha256(fixture.read_bytes()).hexdigest()
        report_bytes = report_text.encode("utf-8")
        report_hash = hashlib.sha256(report_bytes).hexdigest()
        manifest = {
            "schema_version": 1,
            "status": report.run_status,
            "run_kind": "DEMO_SCRIPTED",
            "snapshot_id": report.snapshot_id,
            "fixture_sha256": fixture_hash,
            "decision_hashes": report.decision_hashes,
            "output_hashes": {"report.md": report_hash},
        }
        output_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=output_dir.parent))
        try:
            (staging / "report.md").write_bytes(report_bytes)
            (staging / "manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            staging.replace(output_dir)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    except (DemoInputError, OSError, ValueError) as exc:
        typer.echo(f"Swing demo blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo("DEMO / SCRIPTED")
    typer.echo(f"Report: {output_dir / 'report.md'}")


@app.command("scan")
def scan(
    as_of: date = AS_OF_OPTION,
    output_dir: Path = SCAN_OUTPUT_OPTION,
    data_dir: Path = DATA_DIR_OPTION,
    status_file: Path = STATUS_OPTION,
    calendar_file: Path = CALENDAR_OPTION,
    evidence_file: Path = EVIDENCE_OPTION,
    instrument_class_file: Path = CLASS_OPTION,
    actions_file: Path = ACTIONS_OPTION,
    resolutions_file: Path = RESOLUTIONS_OPTION,
    prospective: bool = PROSPECTIVE_OPTION,
) -> None:
    """Scan an evidence-qualified, exact-date EQ universe for breakouts."""
    try:
        result = scan_as_of(
            as_of,
            data_dir,
            status_file,
            calendar_file,
            evidence_file,
            instrument_class_file,
            actions_file,
            resolutions_file,
            mode="prospective" if prospective else "historical",
        )
        report = write_scan_result(result, output_dir)
    except (
        SnapshotBlocked, OSError, ValueError, KeyError, TypeError, csv.Error, PolarsError
    ) as exc:
        typer.echo(f"Swing scan blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        "Swing scan: "
        + " -> ".join(f"{key}={value}" for key, value in result.coverage_funnel.items())
    )
    typer.echo(f"Report: {report}")


@app.command("review")
def review(
    snapshot: Path = SNAPSHOT_OPTION,
    output_dir: Path = REVIEW_OUTPUT_OPTION,
    reviewer: str = REVIEWER_OPTION,
    recorded: Path = RECORDED_OPTION,
    model_revision: str = MODEL_REVISION_OPTION,
    prompt_revision: str = PROMPT_REVISION_OPTION,
    max_calls: int = MAX_CALLS_OPTION,
    max_cost_usd: float = MAX_COST_OPTION,
    timeout_seconds: int = TIMEOUT_OPTION,
) -> None:
    """Reproduce recorded AI candidate decisions without network access."""
    if reviewer != "recorded":
        typer.echo("Only the offline 'recorded' reviewer is enabled", err=True)
        raise typer.Exit(code=1)
    try:
        snapshot_id, candidates = load_scan_candidates(snapshot)
        if any(candidate.snapshot_id != snapshot_id for candidate in candidates):
            raise ReviewerError("Candidate snapshot identity is inconsistent")
        result = review_candidates(
            candidates,
            RecordedReviewer(recorded),
            recorded_model_metadata(model_revision, prompt_revision),
            ReviewBudget(
                maximum_calls=max_calls,
                maximum_cost_usd=Decimal(str(max_cost_usd)),
                timeout_seconds=timeout_seconds,
                maximum_retries=1,
            ),
            snapshot_id=snapshot_id,
        )
        report = write_review_result(result, output_dir)
    except (
        ReviewerError, OSError, ValueError, TypeError, KeyError, PolarsError, csv.Error
    ) as exc:
        typer.echo(f"Swing review blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Swing review: {result.run_status}; accepted={result.accepted}; "
        f"rejected={result.rejected}; failures={len(result.failures)}"
    )
    typer.echo(f"Report: {report}")


@app.command("replay")
def replay(
    fixture: Path = REPLAY_FIXTURE_OPTION,
    output_dir: Path = REPLAY_OUTPUT_OPTION,
    reviewer: str = REPLAY_REVIEWER_OPTION,
) -> None:
    """Replay paired books from a complete, offline recorded fixture."""
    if reviewer != "recorded":
        typer.echo("Only the offline 'recorded' reviewer is enabled", err=True)
        raise typer.Exit(code=1)
    try:
        fixture_record = load_replay_fixture(fixture)
        result = replay_fixture(fixture_record)
        report = write_replay_result(result, fixture, output_dir)
    except (ReplayError, OSError, ValueError, TypeError, KeyError) as exc:
        typer.echo(f"Swing replay blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Swing replay: {result.run_status}; "
        f"state-chain={result.state_hashes['chain']}"
    )
    typer.echo(f"Report: {report}")


@app.command("evaluate")
def evaluate(
    replay_path: Path = EVALUATE_REPLAY_OPTION,
    protocol_path: Path = EVALUATE_PROTOCOL_OPTION,
    output_dir: Path = EVALUATE_OUTPUT_OPTION,
    model_costs: Path | None = MODEL_COSTS_OPTION,
) -> None:
    """Evaluate a frozen paired replay without changing or promoting it."""
    try:
        replay_result = load_replay_result(replay_path)
        protocol = load_protocol(protocol_path, replay_result)
        costs = None
        if model_costs is not None:
            payload = json.loads(model_costs.read_text(encoding="utf-8"))
            if (
                not isinstance(payload, list)
                or any(type(value) is not int or value < 0 for value in payload)
            ):
                raise EvaluationError("Model cost grid must be a JSON array of paise integers")
            costs = tuple(payload)
        result = evaluate_replay(replay_result, protocol, ai_cost_paise=costs)
        report = write_evaluation(result, output_dir)
    except (EvaluationError, OSError, ValueError, TypeError, KeyError) as exc:
        typer.echo(f"Swing evaluation blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Swing evaluation: {result.status}; "
        f"promotion-eligible={str(result.promotion_eligible).lower()}"
    )
    typer.echo(f"Report: {report}")


@app.command("daily")
def daily(
    mode: str = PAPER_MODE_OPTION,
    as_of: date = PAPER_AS_OF_OPTION,
    fixture: Path = PAPER_FIXTURE_OPTION,
    evaluation: Path = PAPER_EVALUATION_OPTION,
    protocol: Path = PAPER_PROTOCOL_OPTION,
    approval: Path = PAPER_APPROVAL_OPTION,
    state_dir: Path = PAPER_ROOT_OPTION,
) -> None:
    """Run one approved, offline-only supervised paper session."""
    if mode != "paper":
        typer.echo("Only mode=paper is implemented; live operation is unavailable", err=True)
        raise typer.Exit(code=1)
    try:
        run = run_paper_day(
            fixture, evaluation, protocol, approval, state_dir, as_of
        )
    except (PaperOperationError, ReplayError, OSError, ValueError) as exc:
        typer.echo(f"Swing paper run blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Swing paper: {run.run_status}; as-of={run.as_of}; "
        f"outstanding-exits={run.outstanding_exit_count}"
    )
    typer.echo(f"State: {state_dir / 'paper' / as_of.isoformat()}")


@app.command("status")
def status(state_dir: Path = PAPER_ROOT_OPTION) -> None:
    """Read the latest hash-verified paper state without mutating it."""
    try:
        run = latest_paper_run(state_dir)
    except (PaperOperationError, OSError, ValueError, KeyError) as exc:
        typer.echo(f"Swing status blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    if run is None:
        typer.echo("No completed paper session.")
        return
    typer.echo(render_paper_status(run))
