"""Typer commands for the offline swing demo."""

import hashlib
import json
import shutil
import tempfile
from pathlib import Path

import typer

from indian_equity_ai.swing.daily import (
    DemoInputError,
    build_demo_report,
    load_demo_input,
    render_daily_report,
)

app = typer.Typer(help="Offline swing decision demonstrations and validation.")
DEFAULT_FIXTURE = Path(__file__).with_name("fixtures") / "demo.json"
OUTPUT_DIR_OPTION = typer.Option(..., "--output-dir", help="New completed demo directory")
FIXTURE_OPTION = typer.Option(
    DEFAULT_FIXTURE,
    "--fixture",
    help="Strict synthetic demo fixture; defaults to the packaged fixture",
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
