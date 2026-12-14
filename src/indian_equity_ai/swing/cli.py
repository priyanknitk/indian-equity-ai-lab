"""Typer commands for the offline swing workflow and evidence readiness."""

import csv
import hashlib
import json
import shutil
import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import get_args

import typer
from polars.exceptions import PolarsError

from indian_equity_ai.reference.swing_calendar import (
    SESSION_KINDS,
    compose_swing_calendar,
    read_swing_calendar,
    write_swing_calendar,
)
from indian_equity_ai.reference.swing_capture import (
    MANIFEST_FILENAME,
    CaptureError,
    capture_evidence_artifact,
    parse_aware_timestamp,
    resolve_timely_artifact,
    verify_capture_store,
)
from indian_equity_ai.reference.swing_instrument_class import (
    InstrumentClassValidationError,
    import_instrument_class_export,
    validate_instrument_class_csv,
)
from indian_equity_ai.reference.swing_readiness import (
    VERDICT_READY_SCAN,
    evaluate_swing_readiness,
    write_swing_readiness_package,
)
from indian_equity_ai.reference.swing_versions import EvidenceKind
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

app = typer.Typer(help="Offline swing decision demonstrations, evidence capture, and validation.")
DEFAULT_FIXTURE = Path(__file__).with_name("fixtures") / "demo.json"
DEFAULT_STATUS_FILE = Path("data/reference/nse_mii_security_status_observations.csv")
DEFAULT_ACTIONS_FILE = Path("data/reference/corporate_actions.csv")
DEFAULT_RESOLUTIONS_FILE = Path("data/corporate_action_identity_audit/resolutions.csv")
VALID_EVIDENCE_KINDS = set(get_args(EvidenceKind))

OUTPUT_DIR_OPTION = typer.Option(..., "--output-dir", help="New completed demo directory")
FIXTURE_OPTION = typer.Option(
    DEFAULT_FIXTURE,
    "--fixture",
    help="Strict synthetic demo fixture; defaults to the packaged fixture",
)
DATA_DIR_OPTION = typer.Option(Path("data/raw"), "--data-dir")
STATUS_OPTIONAL_OPTION = typer.Option(
    None,
    "--status-observations",
    help="Exact-date NSE MII status observations CSV (auto-resolved with --capture-dir)",
)
CALENDAR_OPTION = typer.Option(..., "--calendar-file")
CALENDAR_OPTIONAL_OPTION = typer.Option(None, "--calendar-file")
EVIDENCE_OPTIONAL_OPTION = typer.Option(None, "--evidence-file")
CAPTURE_DIR_OPTIONAL_OPTION = typer.Option(
    None,
    "--capture-dir",
    help="Verified append-only prospective capture directory",
)
CLASS_OPTIONAL_OPTION = typer.Option(None, "--instrument-class-file")
ACTIONS_OPTIONAL_OPTION = typer.Option(
    None,
    "--actions-file",
    help="Corporate-actions CSV (auto-resolved with --capture-dir)",
)
RESOLUTIONS_OPTION = typer.Option(
    DEFAULT_RESOLUTIONS_FILE,
    "--resolutions-file",
)
SCAN_OUTPUT_OPTION = typer.Option(..., "--output-dir")
AS_OF_OPTION = typer.Option(..., "--as-of", help="After-close NSE decision session")
PROSPECTIVE_OPTION = typer.Option(
    False,
    "--prospective",
    help="Require local capture receipts rather than historical publication proof",
)
COMPLETE_CLASS_OPTION = typer.Option(
    False,
    "--require-complete-class-coverage",
    help="Block if any eligible MII EQ member lacks an explicit instrument-class row",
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

# Calendar authoring options
CAL_OUTPUT_OPTION = typer.Option(..., "--output-file", help="New canonical swing calendar CSV")
CAL_SPEC_OPTION = typer.Option(None, "--spec", help="Explicit exchange-notice JSON spec")
CAL_BASE_OPTION = typer.Option(None, "--base", help="Disjoint base calendar CSV (repeatable)")
CAL_AMENDMENT_OPTION = typer.Option(
    None, "--amendment", help="Dated amendment calendar CSV (repeatable, applied in order)"
)
CAL_START_OPTION = typer.Option(None, "--start", help="Optional first civil date (YYYY-MM-DD)")
CAL_END_OPTION = typer.Option(None, "--end", help="Optional last civil date (YYYY-MM-DD)")
CAL_MIN_SESSIONS_OPTION = typer.Option(
    None, "--min-sessions", help="Minimum documented trading sessions required"
)
CAL_REQUIRE_CUTOFFS_OPTION = typer.Option(
    False, "--require-cutoffs", help="Fail if any session lacks an explicit cutoff_at"
)

# Append-only capture options
CAPTURE_DIR_OPTION = typer.Option(
    ..., "--capture-dir", help="Append-only prospective capture store directory"
)
CAPTURE_INPUT_OPTION = typer.Option(
    ..., "--input", help="Locally supplied, already-authorized evidence artifact"
)
CAPTURE_KIND_OPTION = typer.Option(
    ..., "--kind", help="Evidence kind (mii, bhavcopy, instrument_class, corporate_actions, ...)"
)
CAPTURE_SESSION_OPTION = typer.Option(
    ..., "--session", help="Exact applicable exchange session date (YYYY-MM-DD)"
)
CAPTURE_SOURCE_OPTION = typer.Option(
    ..., "--source", help="Authorized source/product identifier"
)
CAPTURE_AT_OPTION = typer.Option(
    None,
    "--captured-at",
    help="Explicit timezone-aware ISO-8601 capture timestamp (defaults to live UTC now)",
)
CAPTURE_REF_OPTION = typer.Option(
    None, "--capture-ref", help="Optional explicit local capture receipt reference"
)
PUBLICATION_AT_OPTION = typer.Option(
    None,
    "--publication-at",
    help="Explicit timezone-aware ISO-8601 publication timestamp (requires --publication-ref)",
)
PUBLICATION_REF_OPTION = typer.Option(
    None,
    "--publication-ref",
    help="Explicit official publication receipt reference (requires --publication-at)",
)
SUPERSEDES_OPTION = typer.Option(
    None, "--supersedes", help="SHA-256 of earlier version from same kind/session/source"
)
SCHEMA_REF_OPTION = typer.Option(
    None, "--schema-version-ref", help="Optional vendor schema specification version"
)
LICENSE_REF_OPTION = typer.Option(
    None, "--license-ref", help="Optional data-rights/license authorization reference"
)

# Instrument-class import/validator options
IC_INPUT_OPTION = typer.Option(
    ..., "--input", help="Authorized dated vendor export (.csv/.csv.gz) or canonical CSV"
)
IC_SPEC_OPTION = typer.Option(
    None, "--spec", help="Strict InstrumentClassImportSpec JSON (required unless --validate-only)"
)
IC_OUTPUT_OPTION = typer.Option(
    None, "--output-file", help="New canonical instrument-class CSV (unless --validate-only)"
)
IC_DATE_OPTION = typer.Option(
    None, "--observation-date", help="Explicit observation date (YYYY-MM-DD)"
)
IC_STATUS_OPTION = typer.Option(
    None, "--status-observations", help="Optional MII status CSV for coverage verification"
)
IC_REQUIRE_COMPLETE_OPTION = typer.Option(
    False,
    "--require-complete-coverage",
    help="Fail closed if any eligible MII EQ member lacks an explicit class row",
)
IC_VALIDATE_ONLY_OPTION = typer.Option(
    False, "--validate-only", help="Validate an existing canonical instrument-class CSV only"
)
IC_REPORT_OPTION = typer.Option(
    None, "--report-file", help="Optional new JSON audit report file"
)

# Readiness options
READINESS_OUTPUT_OPTION = typer.Option(
    ..., "--output-dir", help="New readiness report and qualification package directory"
)
READINESS_REQUIRED_SESSIONS_OPTION = typer.Option(
    21, "--required-sessions", help="Minimum exchange sessions required through as-of"
)
READINESS_ALLOW_PARTIAL_CLASS_OPTION = typer.Option(
    False,
    "--allow-partial-class-coverage",
    help="Allow unclassified eligible MII EQ members without blocking ST-02 readiness",
)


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
    status_file: Path | None = STATUS_OPTIONAL_OPTION,
    calendar_file: Path = CALENDAR_OPTION,
    evidence_file: Path | None = EVIDENCE_OPTIONAL_OPTION,
    capture_dir: Path | None = CAPTURE_DIR_OPTIONAL_OPTION,
    instrument_class_file: Path | None = CLASS_OPTIONAL_OPTION,
    actions_file: Path | None = ACTIONS_OPTIONAL_OPTION,
    resolutions_file: Path = RESOLUTIONS_OPTION,
    prospective: bool = PROSPECTIVE_OPTION,
    require_complete_class_coverage: bool = COMPLETE_CLASS_OPTION,
) -> None:
    """Scan an evidence-qualified, exact-date EQ universe for breakouts."""
    mode = "prospective" if prospective else "historical"
    try:
        if capture_dir is not None and evidence_file is not None:
            raise SnapshotBlocked("Supply either --evidence-file or --capture-dir, not both")
        if capture_dir is None and evidence_file is None and prospective:
            raise SnapshotBlocked(
                "Prospective scans require either --evidence-file or --capture-dir"
            )

        resolved_evidence = evidence_file
        resolved_status = status_file
        resolved_class = instrument_class_file
        resolved_actions = actions_file

        if capture_dir is not None:
            verify_capture_store(capture_dir)
            resolved_evidence = capture_dir / MANIFEST_FILENAME
            calendar = read_swing_calendar(calendar_file)
            entry = calendar.get(as_of)
            if entry is None or entry.kind not in SESSION_KINDS:
                raise SnapshotBlocked(f"{as_of} is not a documented NSE session")
            if entry.cutoff_at is None:
                raise SnapshotBlocked(f"Cutoff is unset for {as_of}")
            if resolved_status is None:
                resolved_status = resolve_timely_artifact(
                    capture_dir, "mii", as_of, entry.cutoff_at, mode
                )
            if resolved_class is None:
                resolved_class = resolve_timely_artifact(
                    capture_dir, "instrument_class", as_of, entry.cutoff_at, mode
                )
            if resolved_actions is None:
                resolved_actions = resolve_timely_artifact(
                    capture_dir, "corporate_actions", as_of, entry.cutoff_at, mode
                )
        else:
            if resolved_status is None:
                resolved_status = DEFAULT_STATUS_FILE
            if resolved_actions is None:
                resolved_actions = DEFAULT_ACTIONS_FILE
            if resolved_class is None:
                raise SnapshotBlocked(
                    "Supply --instrument-class-file (or use --capture-dir with timely capture)"
                )

        assert resolved_status is not None
        assert resolved_class is not None
        assert resolved_actions is not None

        result = scan_as_of(
            as_of,
            data_dir,
            resolved_status,
            calendar_file,
            resolved_evidence,
            resolved_class,
            resolved_actions,
            resolutions_file,
            mode=mode,
            require_complete_class_coverage=require_complete_class_coverage,
        )
        report = write_scan_result(result, output_dir)
    except (
        SnapshotBlocked,
        CaptureError,
        InstrumentClassValidationError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        csv.Error,
        PolarsError,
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


@app.command("calendar-build")
def calendar_build(
    output_file: Path = CAL_OUTPUT_OPTION,
    spec: Path | None = CAL_SPEC_OPTION,
    base: list[Path] | None = CAL_BASE_OPTION,
    amendment: list[Path] | None = CAL_AMENDMENT_OPTION,
    start: str | None = CAL_START_OPTION,
    end: str | None = CAL_END_OPTION,
    min_sessions: int | None = CAL_MIN_SESSIONS_OPTION,
    require_cutoffs: bool = CAL_REQUIRE_CUTOFFS_OPTION,
) -> None:
    """Compile or merge/amend explicit NSE CM calendar evidence without inference."""
    try:
        calendar = compose_swing_calendar(
            spec_path=spec,
            base_paths=tuple(base or ()),
            amendment_paths=tuple(amendment or ()),
            start=date.fromisoformat(start) if start else None,
            end=date.fromisoformat(end) if end else None,
            min_sessions=min_sessions,
            require_cutoffs=require_cutoffs,
        )
        digest = write_swing_calendar(calendar, output_file)
    except (OSError, ValueError, csv.Error) as exc:
        typer.echo(f"Swing calendar build blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    sessions = sum(day.kind in SESSION_KINDS for day in calendar.values())
    typer.echo(
        f"Swing calendar: civil_days={len(calendar)}; sessions={sessions}; sha256={digest}"
    )
    typer.echo(f"Calendar: {output_file}")


@app.command("capture")
def capture(
    capture_dir: Path = CAPTURE_DIR_OPTION,
    input_path: Path = CAPTURE_INPUT_OPTION,
    kind: str = CAPTURE_KIND_OPTION,
    session: date = CAPTURE_SESSION_OPTION,
    source: str = CAPTURE_SOURCE_OPTION,
    captured_at: str | None = CAPTURE_AT_OPTION,
    capture_ref: str | None = CAPTURE_REF_OPTION,
    publication_at: str | None = PUBLICATION_AT_OPTION,
    publication_ref: str | None = PUBLICATION_REF_OPTION,
    supersedes: str | None = SUPERSEDES_OPTION,
    schema_version_ref: str | None = SCHEMA_REF_OPTION,
    license_ref: str | None = LICENSE_REF_OPTION,
    calendar_file: Path | None = CALENDAR_OPTIONAL_OPTION,
) -> None:
    """Append one locally supplied authorized artifact to the capture receipt store."""
    if kind not in VALID_EVIDENCE_KINDS:
        typer.echo(
            f"Swing capture blocked: unsupported kind {kind!r}; "
            f"expected one of {sorted(VALID_EVIDENCE_KINDS)}",
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        capture_instant = (
            parse_aware_timestamp(captured_at, "captured_at")
            if captured_at is not None
            else datetime.now(UTC)
        )
        pub_instant = (
            parse_aware_timestamp(publication_at, "publication_at")
            if publication_at is not None
            else None
        )
        result = capture_evidence_artifact(
            capture_dir,
            input_path,
            kind=kind,  # type: ignore[arg-type]
            session=session,
            source=source,
            captured_at=capture_instant,
            capture_ref=capture_ref,
            publication_at=pub_instant,
            publication_ref=publication_ref,
            supersedes=supersedes,
            schema_version_ref=schema_version_ref,
            license_ref=license_ref,
            calendar_file=calendar_file,
        )
    except (CaptureError, OSError, ValueError) as exc:
        typer.echo(f"Swing capture blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    summary = (
        f"Swing capture: seq={result.record.sequence}; id={result.record.receipt_id}; "
        f"kind={result.record.kind}; session={result.record.session}; "
        f"sha256={result.record.sha256}"
    )
    if result.timeliness_status is not None:
        summary += f"; timeliness={result.timeliness_status}"
    typer.echo(summary)
    typer.echo(f"Artifact: {result.artifact_path}")
    typer.echo(f"Manifest: {result.manifest_path} (sha256={result.manifest_sha256})")


@app.command("capture-verify")
def capture_verify(
    capture_dir: Path = CAPTURE_DIR_OPTION,
) -> None:
    """Verify the append-only capture receipt chain, artifact hashes, and manifest."""
    try:
        summary = verify_capture_store(capture_dir)
    except (CaptureError, OSError, ValueError) as exc:
        typer.echo(f"Swing capture verification failed: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"Swing capture verified: receipts={summary.receipt_count}; "
        f"sessions={len(summary.sessions)}; head={summary.head_receipt_hash}"
    )
    typer.echo(f"Manifest SHA-256: {summary.manifest_sha256}")


@app.command("import-instrument-class")
def import_instrument_class(
    input_path: Path = IC_INPUT_OPTION,
    spec: Path | None = IC_SPEC_OPTION,
    output_file: Path | None = IC_OUTPUT_OPTION,
    observation_date: str | None = IC_DATE_OPTION,
    status_file: Path | None = IC_STATUS_OPTION,
    require_complete_coverage: bool = IC_REQUIRE_COMPLETE_OPTION,
    validate_only: bool = IC_VALIDATE_ONLY_OPTION,
    report_file: Path | None = IC_REPORT_OPTION,
) -> None:
    """Import or validate a dated, authorized ordinary-share classification export."""
    try:
        parsed_date = date.fromisoformat(observation_date) if observation_date else None
        if validate_only:
            report = validate_instrument_class_csv(
                input_path,
                as_of=parsed_date,
                status_file=status_file,
                require_complete_coverage=require_complete_coverage,
            )
        else:
            if spec is None or output_file is None:
                raise InstrumentClassValidationError(
                    "Supply both --spec and --output-file unless --validate-only is set"
                )
            report = import_instrument_class_export(
                input_path,
                spec,
                output_file,
                observation_date=parsed_date,
                status_file=status_file,
                require_complete_coverage=require_complete_coverage,
            )
        if report_file is not None:
            report_file.parent.mkdir(parents=True, exist_ok=True)
            with report_file.open("x", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
                )
    except (
        InstrumentClassValidationError,
        OSError,
        ValueError,
        csv.Error,
        PolarsError,
    ) as exc:
        typer.echo(f"Swing instrument-class blocked: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    ordinary = report.eq_class_counts.get("ordinary_share", 0)
    typer.echo(
        f"Swing instrument-class: rows={report.total_rows}; eq_rows={report.eq_rows}; "
        f"ordinary_share={ordinary}; complete_mii={report.complete_mii_coverage}"
    )
    if output_file is not None and not validate_only:
        typer.echo(f"Output: {output_file} (sha256={report.output_sha256})")


@app.command("readiness")
def readiness(
    as_of: date = AS_OF_OPTION,
    output_dir: Path = READINESS_OUTPUT_OPTION,
    data_dir: Path = DATA_DIR_OPTION,
    status_file: Path | None = STATUS_OPTIONAL_OPTION,
    calendar_file: Path | None = CALENDAR_OPTIONAL_OPTION,
    evidence_file: Path | None = EVIDENCE_OPTIONAL_OPTION,
    capture_dir: Path | None = CAPTURE_DIR_OPTIONAL_OPTION,
    instrument_class_file: Path | None = CLASS_OPTIONAL_OPTION,
    actions_file: Path | None = ACTIONS_OPTIONAL_OPTION,
    resolutions_file: Path = RESOLUTIONS_OPTION,
    required_sessions: int = READINESS_REQUIRED_SESSIONS_OPTION,
    prospective: bool = PROSPECTIVE_OPTION,
    allow_partial_class_coverage: bool = READINESS_ALLOW_PARTIAL_CLASS_OPTION,
) -> None:
    """Audit real-data readiness and emit deterministic source-qualification templates."""
    try:
        effective_status = (
            status_file
            if status_file is not None or capture_dir is not None
            else DEFAULT_STATUS_FILE
        )
        effective_actions = (
            actions_file
            if actions_file is not None or capture_dir is not None
            else DEFAULT_ACTIONS_FILE
        )
        report = evaluate_swing_readiness(
            as_of,
            data_dir,
            effective_status,
            calendar_file=calendar_file,
            evidence_file=evidence_file,
            capture_dir=capture_dir,
            instrument_class_file=instrument_class_file,
            actions_file=effective_actions,
            resolutions_file=resolutions_file,
            required_sessions=required_sessions,
            mode="prospective" if prospective else "historical",
            require_complete_class_coverage=not allow_partial_class_coverage,
        )
        markdown_path = write_swing_readiness_package(report, output_dir)
    except (OSError, ValueError, csv.Error, PolarsError) as exc:
        typer.echo(f"Swing readiness error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    gates = report["gates"]
    assert isinstance(gates, dict)
    st02 = gates["st02_scan"]
    assert isinstance(st02, dict)
    typer.echo(
        f"Swing readiness: verdict={report['verdict']}; "
        f"st02_blockers={len(st02['blockers'])}; report={markdown_path}"
    )
    if report["verdict"] != VERDICT_READY_SCAN:
        raise typer.Exit(code=1)
