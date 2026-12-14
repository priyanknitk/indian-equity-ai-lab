"""Command-line entry point."""

import csv
import os
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated

import typer
from polars.exceptions import PolarsError
from rich import print

from indian_equity_ai.data_quality.nse_cm_audit import run_nse_cm_quality_audit
from indian_equity_ai.data_quality.reconciliation import reconcile_providers
from indian_equity_ai.data_quality.research_integrity import (
    VERDICT_FAIL,
    ResearchIntegrityError,
    run_research_integrity_gate,
)
from indian_equity_ai.ingestion.nse_bhavcopy import fetch_nse_bhavcopy
from indian_equity_ai.ingestion.nse_calendar import is_nse_session_candidate
from indian_equity_ai.ingestion.nse_cm import (
    NseCmArchiveError,
    NseCmFileNotFound,
    ingest_nse_cm_date,
    ingest_nse_cm_range,
    write_nse_cm_run_summary,
)
from indian_equity_ai.ingestion.nse_corporate_actions import (
    read_nse_corporate_actions_csv,
    write_canonical_corporate_actions_csv,
)
from indian_equity_ai.ingestion.nse_mii_coverage import (
    build_nse_mii_corporate_action_coverage,
    import_nse_mii_snapshot_manifest,
    write_mii_snapshot_manifest_summary,
    write_nse_mii_coverage_csv,
    write_nse_mii_coverage_summary,
)
from indian_equity_ai.ingestion.nse_security_master import (
    build_market_identity_observations,
    read_nse_security_master_csv,
    read_nse_symbol_transitions_csv,
)
from indian_equity_ai.ingestion.pipeline import ingest_symbols
from indian_equity_ai.ingestion.storage import write_symbol_dataset
from indian_equity_ai.ingestion.tejhq import TejHQHistoricalProvider
from indian_equity_ai.ingestion.upstox import UpstoxHistoricalProvider
from indian_equity_ai.reference.adjusted_returns import (
    build_provider_adjusted_returns,
    write_adjusted_return_summary,
)
from indian_equity_ai.reference.corporate_action_adjustment_audit import (
    run_corporate_action_adjustment_audit,
    run_corporate_action_adjustment_comparison,
)
from indian_equity_ai.reference.corporate_action_gap_audit import (
    build_corporate_action_identity_gap_audit,
    read_corporate_action_resolution_csv,
    write_corporate_action_identity_gap_audit,
    write_corporate_action_identity_gap_summary,
)
from indian_equity_ai.reference.corporate_action_resolution import (
    build_corporate_action_resolution_summary,
    resolve_corporate_action_identities,
    write_corporate_action_resolution_csv,
    write_corporate_action_resolution_summary,
)
from indian_equity_ai.reference.corporate_actions import read_corporate_actions_csv
from indian_equity_ai.reference.point_in_time_universe import (
    DEFAULT_SERIES,
    UniversePolicy,
    build_point_in_time_universe,
    write_universe_summary,
)
from indian_equity_ai.reference.research_inputs import (
    ResearchInputPreflightError,
    build_eq_research_inputs,
    read_expected_session_dates,
)
from indian_equity_ai.reference.security_identity import (
    read_identity_observations_csv,
    read_symbol_transitions_csv,
    write_identity_observations_csv,
    write_security_status_observations_csv,
    write_symbol_transitions_csv,
)
from indian_equity_ai.reference.swing_calendar import (
    VERDICT_BLOCKED,
    audit_swing_calendar,
    write_swing_calendar_audit,
)
from indian_equity_ai.reference.swing_preflight import (
    audit_swing_evidence,
    write_swing_evidence_audit,
)
from indian_equity_ai.swing.cli import app as swing_app

app = typer.Typer(help="Indian Equity AI Lab research tools.")
app.add_typer(swing_app, name="swing")
INSTRUMENTS_OPTION = typer.Option(
    Path("config/instruments.csv"), help="CSV with symbol,instrument_key columns"
)
DATA_DIR_OPTION = typer.Option(Path("data/raw"), help="Local raw data directory")
SYMBOLS_FILE_OPTION = typer.Option(
    Path("config/symbols.txt"), help="One NSE trading symbol per line"
)
OUTPUT_FILE_OPTION = typer.Option(
    Path("config/instruments.csv"), help="Output CSV instrument mapping"
)
RECONCILIATION_OUTPUT_OPTION = typer.Option(
    Path("data/reconciliation"), help="Directory for issues.parquet and summary.json"
)
NSE_CORPORATE_ACTIONS_INPUT_OPTION = typer.Option(
    ..., "--input", help="CSV downloaded from NSE"
)
NSE_CORPORATE_ACTIONS_OUTPUT_OPTION = typer.Option(
    Path("data/reference/corporate_actions.csv"),
    "--output",
    help="Canonical normalized corporate-actions CSV",
)
NSE_CORPORATE_ACTIONS_RETRIEVED_OPTION = typer.Option(
    None, help="Download date (YYYY-MM-DD); defaults to today"
)
NSE_MII_MANIFEST_INPUT_OPTION = typer.Option(
    ..., "--manifest", help="CSV manifest with file_path,observation_date[,source_url]"
)
NSE_MII_BATCH_IDENTITY_OUTPUT_OPTION = typer.Option(
    Path("data/reference/nse_mii_identity_observations.csv"),
    "--identity-output",
    help="Combined canonical MII identity-observation CSV",
)
NSE_MII_BATCH_STATUS_OUTPUT_OPTION = typer.Option(
    Path("data/reference/nse_mii_security_status_observations.csv"),
    "--status-output",
    help="Combined canonical MII security-status CSV",
)
NSE_MII_BATCH_SUMMARY_OUTPUT_OPTION = typer.Option(
    Path("data/reference/nse_mii_import_summary.json"),
    "--summary",
    help="Snapshot-by-snapshot ingestion summary JSON",
)
NSE_MII_COVERAGE_IDENTITIES_OPTION = typer.Option(
    [Path("data/reference/nse_mii_identity_observations.csv")],
    "--identities",
    help="Canonical MII identity CSV; repeat to combine files",
)
NSE_MII_COVERAGE_OUTPUT_OPTION = typer.Option(
    Path("data/nse_mii_coverage"),
    "--output-dir",
    help="Directory for corporate_action_coverage.csv and summary.json",
)
NSE_SECURITY_MASTER_INPUT_OPTION = typer.Option(
    ..., "--input", help="NSE CM MII security-master CSV or CSV.GZ"
)
NSE_SECURITY_OBSERVATION_OUTPUT_OPTION = typer.Option(
    Path("data/reference/identity_observations.csv"),
    help="Canonical identity-observation CSV",
)
NSE_SECURITY_STATUS_OUTPUT_OPTION = typer.Option(
    Path("data/reference/security_status_observations.csv"),
    help="Canonical MII status-observation CSV",
)
NSE_SYMBOL_CHANGE_INPUT_OPTION = typer.Option(
    ..., "--input", help="NSE symbolchange.csv export"
)
NSE_SYMBOL_CHANGE_OUTPUT_OPTION = typer.Option(
    Path("data/reference/symbol_transitions.csv"),
    help="Canonical symbol-transition CSV",
)
MARKET_IDENTITY_OUTPUT_OPTION = typer.Option(
    Path("data/reference/market_identity_observations.csv"),
    help="Canonical identity-observation CSV",
)
NSE_CM_ARCHIVE_DIR_OPTION = typer.Option(
    Path("data/source/nse_cm_bhavcopy"),
    "--archive-dir",
    help="Immutable NSE CM source archive directory",
)
NSE_CM_DATA_DIR_OPTION = typer.Option(
    Path("data/raw"),
    "--data-dir",
    help="Normalized NSE CM all-series data root",
)
NSE_CM_SCHEMA_OPTION = typer.Option(
    "auto",
    "--schema",
    help="auto, legacy-v1, legacy-v2, legacy-auto, or udiff-v1",
)
NSE_CM_SUMMARY_OPTION = typer.Option(
    Path("data/nse_cm_ingestion/summary.json"),
    "--summary",
    help="Range-ingestion summary JSON",
)
NSE_CM_INPUT_OPTION = typer.Option(
    None, "--input", help="Optional local NSE CM CSV/CSV.GZ/ZIP archive"
)
NSE_CM_QUALITY_OUTPUT_OPTION = typer.Option(
    Path("data/nse_cm_quality_audit"),
    "--output-dir",
    help="Directory for all-series coverage, warning, identity and integrity reports",
)

CORPORATE_ACTIONS_RESOLUTION_INPUT_OPTION = typer.Option(
    Path("data/reference/corporate_actions.csv"),
    "--actions",
    help="Canonical corporate-actions CSV",
)
IDENTITY_SNAPSHOT_INPUTS_OPTION = typer.Option(
    [Path("data/reference/identity_observations.csv")],
    "--identities",
    help="Exact-date NSE MII identity-observation CSV; repeat for multiple snapshots",
)
MARKET_IDENTITY_INPUT_OPTION = typer.Option(
    Path("data/reference/market_identity_observations.csv"),
    "--market-identities",
    help="Optional market-derived identity observations CSV",
)
SYMBOL_TRANSITIONS_INPUT_OPTION = typer.Option(
    Path("data/reference/symbol_transitions.csv"),
    "--transitions",
    help="Optional explicit NSE symbol-transition CSV",
)
CORPORATE_ACTIONS_RESOLUTION_OUTPUT_OPTION = typer.Option(
    Path("data/corporate_action_identity_audit"),
    "--output-dir",
    help="Directory for resolutions.csv and summary.json",
)
CORPORATE_ACTION_GAP_AUDIT_INPUT_OPTION = typer.Option(
    Path("data/corporate_action_identity_audit/resolutions.csv"),
    "--resolutions",
    help="Per-action resolution CSV produced by the identity resolver",
)
CORPORATE_ACTION_GAP_IDENTITY_INPUTS_OPTION = typer.Option(
    [],
    "--identities",
    help="Optional dated NSE MII identity CSV; repeat for multiple snapshots",
)
CORPORATE_ACTION_GAP_MARKET_INPUT_OPTION = typer.Option(
    Path("data/reference/market_identity_observations.csv"),
    "--market-identities",
    help="Optional market-derived identity observations CSV",
)
CORPORATE_ACTION_GAP_OUTPUT_OPTION = typer.Option(
    Path("data/corporate_action_identity_audit/gap_audit"),
    "--output-dir",
    help="Directory for gap_details.csv and summary.json",
)




CORPORATE_ACTION_ADJUSTMENT_ACTIONS_OPTION = typer.Option(
    Path("data/reference/corporate_actions.csv"),
    "--actions",
    help="Canonical corporate-actions CSV",
)
CORPORATE_ACTION_ADJUSTMENT_RESOLUTIONS_OPTION = typer.Option(
    Path("data/corporate_action_identity_audit/resolutions.csv"),
    "--resolutions",
    help="Exact-date identity resolver output CSV",
)
CORPORATE_ACTION_ADJUSTMENT_DATA_OPTION = typer.Option(
    Path("data/raw"),
    "--data-dir",
    help="Root directory containing provider market datasets (symbol or date partitions)",
)
CORPORATE_ACTION_ADJUSTMENT_PROVIDER_OPTION = typer.Option(
    "tejhq", "--provider", help="Stored provider directory name (default: tejhq)"
)
CORPORATE_ACTION_ADJUSTMENT_OUTPUT_OPTION = typer.Option(
    Path("data/corporate_action_adjustment_audit"),
    "--output-dir",
    help="Directory for event-level CSV and summary.json",
)
POINT_IN_TIME_STATUS_INPUT_OPTION = typer.Option(
    Path("data/reference/nse_mii_security_status_observations.csv"),
    "--status-observations",
    help="Canonical exact-date MII security-status CSV",
)
POINT_IN_TIME_DATA_DIR_OPTION = typer.Option(
    Path("data/raw"),
    "--data-dir",
    help="Root containing provider=nse_cm_all_series daily Parquet",
)
POINT_IN_TIME_OUTPUT_OPTION = typer.Option(
    Path("data/point_in_time_universe"),
    "--output-dir",
    help="Directory for date-partitioned membership Parquet and summary.json",
)
ADJUSTED_RETURN_ACTIONS_OPTION = typer.Option(
    Path("data/reference/corporate_actions.csv"),
    "--actions",
    help="Canonical corporate-actions CSV",
)
ADJUSTED_RETURN_RESOLUTIONS_OPTION = typer.Option(
    Path("data/corporate_action_identity_audit/resolutions.csv"),
    "--resolutions",
    help="Exact-date corporate-action identity resolutions",
)
ADJUSTED_RETURN_OUTPUT_OPTION = typer.Option(
    Path("data/derived/adjusted_returns"),
    "--output-dir",
    help="Directory for adjusted-price and return Parquet datasets",
)
ADJUSTED_RETURN_DATA_DIR_OPTION = typer.Option(
    Path("data/raw"), "--data-dir", help="Root containing raw provider datasets"
)
RESEARCH_INPUT_OUTPUT_OPTION = typer.Option(
    Path("data/research_inputs/eq_panel"),
    "--output-dir",
    help="Directory for EQ research panel, PIT evidence and summary.json",
)
RESEARCH_INPUT_EXPECTED_SESSIONS_OPTION = typer.Option(
    None,
    "--expected-sessions",
    help="Optional one-date-per-line/CSV list used for missing-partition gates",
)
CORPORATE_ACTION_COMPARISON_OUTPUT_OPTION = typer.Option(
    Path("data/corporate_action_adjustment_comparison"),
    "--output-dir",
    help="Directory for provider-specific audits and comparison reports",
)
RESEARCH_INTEGRITY_OUTPUT_OPTION = typer.Option(
    Path("data/research_integrity"),
    "--output-dir",
    help="Directory for the verdict summary.json",
)

def _read_symbols(path: Path) -> list[str]:
    if not path.exists():
        raise typer.BadParameter(f"Symbols file not found: {path}")
    symbols = [
        line.strip().upper()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not symbols:
        raise typer.BadParameter("No symbols found")
    return symbols


@app.command()
def status() -> None:
    """Show the current scaffold status."""
    print("[bold]Indian Equity AI Lab[/bold] — data foundation initialized.")
    print("Historical provider: TejHQ public NSE Parquet")
    print("Daily verification source: official NSE CM-UDiFF Bhavcopy")
    print("Storage: local Parquet with JSON provenance manifests")


@app.command("ingest-tejhq")
def ingest_tejhq(
    start: str = typer.Option(..., help="Start date inclusive (YYYY-MM-DD)"),
    end: str = typer.Option(..., help="End date inclusive (YYYY-MM-DD)"),
    symbols_file: Path = SYMBOLS_FILE_OPTION,
    data_dir: Path = DATA_DIR_OPTION,
    all_symbols: bool = typer.Option(
        False, "--all-symbols", help="Ingest every NSE EQ symbol found in TejHQ"
    ),
) -> None:
    """Backfill daily NSE EQ OHLCV from TejHQ's public Parquet dataset."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last:
        raise typer.BadParameter("start must be on or before end")
    provider = TejHQHistoricalProvider()

    if all_symbols:
        frame = provider.fetch_universe(first, last)
        if frame.is_empty():
            raise typer.BadParameter("TejHQ returned no NSE EQ rows for this date range")
        imported_symbols = 0
        imported_rows = 0
        for symbol, group in frame.partition_by("symbol", as_dict=True).items():
            symbol_name = symbol[0] if isinstance(symbol, tuple) else symbol
            write_symbol_dataset(
                group, data_dir, provider.name, str(symbol_name),
                first.isoformat(), last.isoformat(),
            )
            imported_symbols += 1
            imported_rows += group.height
            print(f"[green]OK[/green] {symbol_name}: {group.height} rows")
        print(
            f"[bold green]Completed:[/bold green] {imported_symbols} symbols / "
            f"{imported_rows} rows ({first} through {last})"
        )
        return

    symbols = _read_symbols(symbols_file)
    results = ingest_symbols(
        provider, {symbol: "" for symbol in symbols}, first, last, data_dir,
        on_result=lambda symbol, path, rows: print(
            f"[green]OK[/green] {symbol}: {rows} rows -> {path}"
        ),
    )
    print(f"[bold green]Completed:[/bold green] {len(results)} symbol datasets")


@app.command("ingest-nse-bhavcopy")
def ingest_nse(
    trading_date: str = typer.Option(..., "--date", help="NSE trading date (YYYY-MM-DD)"),
    data_dir: Path = DATA_DIR_OPTION,
) -> None:
    """Download official NSE Bhavcopy for one date and persist all valid EQ symbols."""
    day = date.fromisoformat(trading_date)
    frame = fetch_nse_bhavcopy(day)
    count = 0
    for symbol, group in frame.partition_by("symbol", as_dict=True).items():
        symbol_name = symbol[0] if isinstance(symbol, tuple) else symbol
        write_symbol_dataset(
            group, data_dir, "nse_bhavcopy", str(symbol_name),
            day.isoformat(), day.isoformat(),
        )
        count += 1
    print(f"[bold green]Imported:[/bold green] {count} NSE EQ symbols for {day}")


@app.command("ingest-nse-range")
def ingest_nse_range(
    start: str = typer.Option(..., help="Start date inclusive (YYYY-MM-DD)"),
    end: str = typer.Option(..., help="End date inclusive (YYYY-MM-DD)"),
    data_dir: Path = DATA_DIR_OPTION,
    sleep_seconds: float = typer.Option(1.0, help="Pause between NSE session requests"),
) -> None:
    """Import NSE Bhavcopies across a range, including configured weekend sessions."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    cutover = date(2024, 7, 8)
    if first > last:
        raise typer.BadParameter("start must be on or before end")
    if first < cutover:
        raise typer.BadParameter("Direct NSE CM-UDiFF imports start on 2024-07-08")
    if sleep_seconds < 0:
        raise typer.BadParameter("sleep-seconds must be non-negative")

    current = first
    imported_sessions = 0
    imported_rows = 0
    while current <= last:
        if is_nse_session_candidate(current):
            try:
                frame = fetch_nse_bhavcopy(current)
            except FileNotFoundError:
                print(f"[yellow]No Bhavcopy[/yellow] {current} (holiday or not published)")
            else:
                for symbol, group in frame.partition_by("symbol", as_dict=True).items():
                    symbol_name = symbol[0] if isinstance(symbol, tuple) else symbol
                    write_symbol_dataset(
                        group, data_dir, "nse_bhavcopy", str(symbol_name),
                        current.isoformat(), current.isoformat(),
                    )
                imported_sessions += 1
                imported_rows += frame.height
                print(f"[green]OK[/green] {current}: {frame.height} EQ rows")
            if current < last and sleep_seconds:
                time.sleep(sleep_seconds)
        current += timedelta(days=1)

    print(
        f"[bold green]Imported {imported_sessions} sessions / "
        f"{imported_rows} rows[/bold green] from {first} through {last}"
    )


@app.command("ingest-nse-cm")
def ingest_nse_cm_command(
    trading_date: str = typer.Option(
        ..., "--date", help="NSE trading date (YYYY-MM-DD)"
    ),
    archive_dir: Path = NSE_CM_ARCHIVE_DIR_OPTION,
    data_dir: Path = NSE_CM_DATA_DIR_OPTION,
    schema: str = NSE_CM_SCHEMA_OPTION,
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Fail on logical-key conflicts or rows with the wrong trading date",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Download/parse and report without normalized writes"
    ),
    refresh_archive: bool = typer.Option(
        False,
        "--refresh-archive",
        help="Redownload and verify an existing archive SHA-256",
    ),
    input_file: Path | None = NSE_CM_INPUT_OPTION,
) -> None:
    """Ingest one official NSE CM Bhavcopy while retaining every series."""
    day = date.fromisoformat(trading_date)
    try:
        result = ingest_nse_cm_date(
            day,
            archive_dir,
            data_dir,
            schema=schema,
            strict=strict,
            dry_run=dry_run,
            refresh_archive=refresh_archive,
            local_file=input_file,
        )
    except NseCmFileNotFound as exc:
        raise typer.BadParameter(str(exc)) from exc
    except NseCmArchiveError as exc:
        raise typer.BadParameter(str(exc)) from exc
    print(
        f"[bold]{result.status}[/bold] {result.trading_date}: "
        f"{result.source_generation}, {result.raw_rows} raw / "
        f"{result.output_rows} normalized rows"
    )
    print(
        f"Duplicates: {result.duplicate_rows}; conflicts: {result.conflict_rows}; "
        f"warnings: {result.warning_rows}"
    )
    print(f"Archive: {result.archive_path}")
    print(f"Output: {result.output_path}")


@app.command("ingest-nse-cm-range")
def ingest_nse_cm_range_command(
    start: str = typer.Option(..., help="Start date inclusive (YYYY-MM-DD)"),
    end: str = typer.Option(..., help="End date inclusive (YYYY-MM-DD)"),
    archive_dir: Path = NSE_CM_ARCHIVE_DIR_OPTION,
    data_dir: Path = NSE_CM_DATA_DIR_OPTION,
    summary_file: Path = NSE_CM_SUMMARY_OPTION,
    schema: str = NSE_CM_SCHEMA_OPTION,
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Fail on logical-key conflicts or rows with the wrong trading date",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Download/parse and report without normalized writes"
    ),
    refresh_archive: bool = typer.Option(
        False,
        "--refresh-archive",
        help="Redownload and verify existing archive SHA-256 values",
    ),
    scan_all_dates: bool = typer.Option(
        False,
        "--scan-all-dates",
        help="Check every calendar date, including historical weekend sessions",
    ),
) -> None:
    """Backfill an all-series NSE CM date range with per-date archives."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    try:
        result = ingest_nse_cm_range(
            first,
            last,
            archive_dir,
            data_dir,
            schema=schema,
            strict=strict,
            dry_run=dry_run,
            scan_all_dates=scan_all_dates,
            refresh_archive=refresh_archive,
        )
    except NseCmArchiveError as exc:
        raise typer.BadParameter(str(exc)) from exc
    write_nse_cm_run_summary(result, summary_file)
    totals = {
        status: sum(item.status == status for item in result.results)
        for status in {
            item.status for item in result.results
        }
    }
    print(f"[bold]NSE CM all-series ingestion[/bold] {first} through {last}")
    print(f"Statuses: {dict(sorted(totals.items()))}")
    print(f"Raw rows: {sum(item.raw_rows for item in result.results)}")
    print(f"Normalized rows: {sum(item.output_rows for item in result.results)}")
    print(f"Conflicts: {sum(item.conflict_rows for item in result.results)}")
    print(f"Summary: {summary_file}")


@app.command("import-nse-corporate-actions")
def import_nse_corporate_actions(
    input_file: Path = NSE_CORPORATE_ACTIONS_INPUT_OPTION,
    output_file: Path = NSE_CORPORATE_ACTIONS_OUTPUT_OPTION,
    retrieved_on: str | None = NSE_CORPORATE_ACTIONS_RETRIEVED_OPTION,
) -> None:
    """Normalize a downloaded NSE corporate-actions CSV."""
    if not input_file.exists():
        raise typer.BadParameter(f"Input CSV not found: {input_file}")
    result = read_nse_corporate_actions_csv(
        input_file,
        date.fromisoformat(retrieved_on) if retrieved_on else date.today(),
    )
    write_canonical_corporate_actions_csv(result.actions, output_file)
    print(f"[bold green]Imported:[/bold green] {len(result.actions)} unique events")
    print(f"Duplicate rows: {result.duplicate_rows}")
    print(f"Skipped rows: {result.skipped_rows}")
    print(f"Output: {output_file}")
    for warning in result.warnings:
        print(f"[yellow]Warning:[/yellow] {warning}")



@app.command("import-nse-mii-snapshots")
def import_nse_mii_snapshots_command(
    manifest_file: Path = NSE_MII_MANIFEST_INPUT_OPTION,
    identity_output: Path = NSE_MII_BATCH_IDENTITY_OUTPUT_OPTION,
    status_output: Path = NSE_MII_BATCH_STATUS_OUTPUT_OPTION,
    summary_output: Path = NSE_MII_BATCH_SUMMARY_OUTPUT_OPTION,
) -> None:
    """Import a manifest of explicitly dated NSE CM MII snapshots."""
    if not manifest_file.exists():
        raise typer.BadParameter(f"MII snapshot manifest not found: {manifest_file}")
    result = import_nse_mii_snapshot_manifest(manifest_file)
    write_identity_observations_csv(result.identity_observations, identity_output)
    write_security_status_observations_csv(result.status_observations, status_output)
    write_mii_snapshot_manifest_summary(
        result.snapshot_summaries,
        result.skipped_rows,
        result.duplicate_rows,
        result.warnings,
        summary_output,
    )
    print(f"[bold green]Imported snapshots:[/bold green] {len(result.snapshot_summaries)}")
    print(f"Identity observations: {len(result.identity_observations)}")
    print(f"Status observations: {len(result.status_observations)}")
    print(f"Skipped rows: {result.skipped_rows}")
    print(f"Duplicate rows: {result.duplicate_rows}")
    print(f"Identity output: {identity_output}")
    print(f"Status output: {status_output}")
    print(f"Import summary: {summary_output}")
    for warning in result.warnings:
        print(f"[yellow]Warning:[/yellow] {warning}")


@app.command("audit-nse-mii-coverage")
def audit_nse_mii_coverage_command(
    actions_file: Path = CORPORATE_ACTIONS_RESOLUTION_INPUT_OPTION,
    identity_files: list[Path] = NSE_MII_COVERAGE_IDENTITIES_OPTION,
    output_dir: Path = NSE_MII_COVERAGE_OUTPUT_OPTION,
) -> None:
    """Audit exact ex-date NSE MII coverage for corporate actions."""
    if not actions_file.exists():
        raise typer.BadParameter(f"Corporate-actions file not found: {actions_file}")
    for path in identity_files:
        if not path.exists():
            raise typer.BadParameter(f"MII identity-observations file not found: {path}")
    actions = read_corporate_actions_csv(actions_file)
    observations = []
    for path in identity_files:
        observations.extend(read_identity_observations_csv(path))
    rows, summary = build_nse_mii_corporate_action_coverage(actions, observations)
    write_nse_mii_coverage_csv(rows, output_dir / "corporate_action_coverage.csv")
    write_nse_mii_coverage_summary(summary, output_dir / "summary.json")
    print("[bold]NSE MII exact-date coverage[/bold]")
    print(f"Corporate actions: {summary['total_corporate_actions']}")
    print(f"MII snapshot dates: {summary['mii_snapshot_date_count']}")
    print(f"Exact symbol/series matches: {summary['exact_symbol_series_matches']}")
    print(f"Coverage statuses: {summary['coverage_status_counts']}")
    print(f"Detailed coverage: {output_dir / 'corporate_action_coverage.csv'}")
    print(f"Summary: {output_dir / 'summary.json'}")


@app.command("import-nse-security-master")
def import_nse_security_master(
    input_file: Path = NSE_SECURITY_MASTER_INPUT_OPTION,
    observation_date: str = typer.Option(
        ..., "--date", help="Snapshot date (YYYY-MM-DD)"
    ),
    identity_output: Path = NSE_SECURITY_OBSERVATION_OUTPUT_OPTION,
    status_output: Path = NSE_SECURITY_STATUS_OUTPUT_OPTION,
) -> None:
    """Normalize one dated NSE CM MII security-master snapshot."""
    if not input_file.exists():
        raise typer.BadParameter(f"Input security master not found: {input_file}")
    result = read_nse_security_master_csv(
        input_file, date.fromisoformat(observation_date)
    )
    write_identity_observations_csv(result.identity_observations, identity_output)
    write_security_status_observations_csv(result.status_observations, status_output)
    print(
        f"[bold green]Imported:[/bold green] "
        f"{len(result.identity_observations)} identity/status observations"
    )
    print(f"Duplicate rows: {result.duplicate_rows}")
    print(f"Skipped rows: {result.skipped_rows}")
    print(f"Identity output: {identity_output}")
    print(f"Status output: {status_output}")
    for warning in result.warnings:
        print(f"[yellow]Warning:[/yellow] {warning}")


@app.command("import-nse-symbol-changes")
def import_nse_symbol_changes(
    input_file: Path = NSE_SYMBOL_CHANGE_INPUT_OPTION,
    output: Path = NSE_SYMBOL_CHANGE_OUTPUT_OPTION,
) -> None:
    """Normalize NSE's explicitly dated symbol-change history."""
    if not input_file.exists():
        raise typer.BadParameter(f"Input symbol-change CSV not found: {input_file}")
    result = read_nse_symbol_transitions_csv(input_file)
    write_symbol_transitions_csv(result.transitions, output)
    print(f"[bold green]Imported:[/bold green] {len(result.transitions)} transitions")
    print(f"Duplicate rows: {result.duplicate_rows}")
    print(f"Skipped rows: {result.skipped_rows}")
    print(f"Output: {output}")
    for warning in result.warnings:
        print(f"[yellow]Warning:[/yellow] {warning}")


@app.command("build-market-identity-observations")
def build_market_identity_observations_command(
    provider: str = typer.Option(..., help="Stored provider directory name"),
    data_dir: Path = DATA_DIR_OPTION,
    output: Path = MARKET_IDENTITY_OUTPUT_OPTION,
) -> None:
    """Build exact-date identity observations from enriched market rows."""
    observations, skipped_rows = build_market_identity_observations(
        data_dir, provider
    )
    write_identity_observations_csv(observations, output)
    print(f"[bold green]Wrote:[/bold green] {len(observations)} observations")
    print(f"Rows lacking identity schema: {skipped_rows}")
    print(f"Output: {output}")



@app.command("resolve-corporate-action-identities")
def resolve_corporate_action_identities_command(
    actions_file: Path = CORPORATE_ACTIONS_RESOLUTION_INPUT_OPTION,
    identity_files: list[Path] = IDENTITY_SNAPSHOT_INPUTS_OPTION,
    market_identity_file: Path | None = MARKET_IDENTITY_INPUT_OPTION,
    transitions_file: Path | None = SYMBOL_TRANSITIONS_INPUT_OPTION,
    output_dir: Path = CORPORATE_ACTIONS_RESOLUTION_OUTPUT_OPTION,
) -> None:
    """Resolve corporate actions from exact-date identity evidence, not OHLCV bars."""
    if not actions_file.exists():
        raise typer.BadParameter(f"Corporate-actions file not found: {actions_file}")
    for path in identity_files:
        if not path.exists():
            raise typer.BadParameter(f"Identity-observations file not found: {path}")
    if transitions_file is not None and not transitions_file.exists():
        raise typer.BadParameter(f"Symbol-transitions file not found: {transitions_file}")

    actions = read_corporate_actions_csv(actions_file)
    observations = []
    for path in identity_files:
        observations.extend(read_identity_observations_csv(path))
    if market_identity_file is not None and market_identity_file.exists():
        observations.extend(read_identity_observations_csv(market_identity_file))
    transitions = (
        read_symbol_transitions_csv(transitions_file)
        if transitions_file is not None else []
    )
    resolutions = resolve_corporate_action_identities(
        actions, observations, transitions
    )
    summary = build_corporate_action_resolution_summary(resolutions)
    write_corporate_action_resolution_csv(
        resolutions, output_dir / "resolutions.csv"
    )
    write_corporate_action_resolution_summary(
        summary, output_dir / "summary.json"
    )
    print("[bold]Corporate-action identity resolution[/bold]")
    print(f"Total actions: {summary['total_actions']}")
    print(f"Resolved: {summary['resolved_actions']}")
    print(f"Unresolved: {summary['unresolved_actions']}")
    for status, count in summary["status_counts"].items():
        print(f"  {status}: {count}")
    print(f"Detailed results: {output_dir / 'resolutions.csv'}")
    print(f"Summary: {output_dir / 'summary.json'}")



@app.command("audit-corporate-action-identity-gaps")
def audit_corporate_action_identity_gaps_command(
    resolutions_file: Path = CORPORATE_ACTION_GAP_AUDIT_INPUT_OPTION,
    identity_files: list[Path] = CORPORATE_ACTION_GAP_IDENTITY_INPUTS_OPTION,
    market_identity_file: Path | None = CORPORATE_ACTION_GAP_MARKET_INPUT_OPTION,
    output_dir: Path = CORPORATE_ACTION_GAP_OUTPUT_OPTION,
) -> None:
    """Diagnose unresolved identity coverage without changing resolver outcomes."""
    if not resolutions_file.exists():
        raise typer.BadParameter(f"Resolution CSV not found: {resolutions_file}")
    for path in identity_files:
        if not path.exists():
            raise typer.BadParameter(f"Identity-observations file not found: {path}")

    resolutions = read_corporate_action_resolution_csv(resolutions_file)
    identity_observations = []
    for path in identity_files:
        identity_observations.extend(read_identity_observations_csv(path))
    market_observations = (
        read_identity_observations_csv(market_identity_file)
        if market_identity_file is not None and market_identity_file.exists()
        else []
    )
    rows, summary = build_corporate_action_identity_gap_audit(
        resolutions, identity_observations, market_observations
    )
    write_corporate_action_identity_gap_audit(
        rows, output_dir / "gap_details.csv"
    )
    write_corporate_action_identity_gap_summary(
        summary, output_dir / "summary.json"
    )
    print("[bold]Corporate-action identity gap audit[/bold]")
    print(f"Total resolutions: {summary['total_resolutions']}")
    print(f"Unresolved actions: {summary['unresolved_actions']}")
    print(f"Distinct unresolved symbols: {summary['distinct_unresolved_symbols']}")
    print(f"Diagnostic categories: {summary['diagnostic_category_counts']}")
    print(f"Detailed gaps: {output_dir / 'gap_details.csv'}")
    print(f"Summary: {output_dir / 'summary.json'}")



@app.command("audit-corporate-action-adjustments")
def audit_corporate_action_adjustments_command(
    actions_file: Path = CORPORATE_ACTION_ADJUSTMENT_ACTIONS_OPTION,
    resolutions_file: Path = CORPORATE_ACTION_ADJUSTMENT_RESOLUTIONS_OPTION,
    data_dir: Path = CORPORATE_ACTION_ADJUSTMENT_DATA_OPTION,
    provider: str = CORPORATE_ACTION_ADJUSTMENT_PROVIDER_OPTION,
    output_dir: Path = CORPORATE_ACTION_ADJUSTMENT_OUTPUT_OPTION,
) -> None:
    """Compare raw pre-ex-date and ex-date bars for split/bonus actions."""
    if not actions_file.exists():
        raise typer.BadParameter(f"Corporate-actions file not found: {actions_file}")
    if not resolutions_file.exists():
        raise typer.BadParameter(f"Identity resolutions file not found: {resolutions_file}")
    if not data_dir.exists():
        raise typer.BadParameter(f"Market data directory not found: {data_dir}")
    summary = run_corporate_action_adjustment_audit(
        actions_file, resolutions_file, data_dir, output_dir, provider
    )
    print("[bold]Corporate-action split and bonus adjustment audit[/bold]")
    print(f"Split/bonus actions: {summary['total_split_bonus_actions']}")
    print(f"Raw pre/ex-date bars available: {summary['rows_with_raw_pre_and_ex_date_bars']}")
    print(f"Audit statuses: {summary['audit_status_counts']}")
    print(f"Detailed audit: {output_dir / 'corporate_action_adjustment_audit.csv'}")
    print(f"Summary: {output_dir / 'summary.json'}")
    print("[yellow]Price-ratio deviations are diagnostic only; no automatic corrections are made.[/yellow]")


@app.command("build-point-in-time-universe")
def build_point_in_time_universe_command(
    start: str = typer.Option(..., help="First decision date (YYYY-MM-DD)"),
    end: str = typer.Option(..., help="Last decision date (YYYY-MM-DD)"),
    status_file: Path = POINT_IN_TIME_STATUS_INPUT_OPTION,
    data_dir: Path = POINT_IN_TIME_DATA_DIR_OPTION,
    output_dir: Path = POINT_IN_TIME_OUTPUT_OPTION,
    series: str = typer.Option(
        ",".join(DEFAULT_SERIES),
        help="Comma-separated MII/Bhavcopy series policy",
    ),
    liquidity_lookback: int = typer.Option(
        20, help="Observed market sessions available on or before decision date"
    ),
    min_price: float | None = typer.Option(
        None, help="Optional minimum decision-date close"
    ),
    min_average_volume: float | None = typer.Option(
        None, help="Optional minimum average volume over the lookback"
    ),
    min_average_turnover: float | None = typer.Option(
        None, help="Optional minimum average traded value over the lookback"
    ),
    min_observations: int | None = typer.Option(
        None, help="Optional minimum distinct market observation dates"
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Replace existing universe files after explicit approval",
    ),
) -> None:
    """Build after-close point-in-time universe evidence for next sessions."""
    if not status_file.exists():
        raise typer.BadParameter(
            f"Security-status observations file not found: {status_file}"
        )
    if not data_dir.exists():
        raise typer.BadParameter(f"Market data directory not found: {data_dir}")
    try:
        policy = UniversePolicy(
            series=tuple(series.split(",")),
            liquidity_lookback_sessions=liquidity_lookback,
            min_price=min_price,
            min_average_volume=min_average_volume,
            min_average_turnover=min_average_turnover,
            min_observations=min_observations,
        )
        result = build_point_in_time_universe(
            status_file,
            data_dir,
            date.fromisoformat(start),
            date.fromisoformat(end),
            output_dir,
            policy,
            overwrite=overwrite,
        )
    except (ValueError, FileExistsError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    summary_path = output_dir / "summary.json"
    write_universe_summary(result, summary_path)
    print("[bold]Point-in-time universe build[/bold]")
    print(f"Decision dates written: {result.summary['decision_dates_written']}")
    print(f"Rows: {result.summary['rows']}")
    print(f"Membership statuses: {result.summary['membership_status_counts']}")
    print(f"Tradability statuses: {result.summary['tradability_status_counts']}")
    print(f"Summary: {summary_path}")


@app.command("compare-corporate-action-adjustments")
def compare_corporate_action_adjustments_command(
    actions_file: Path = CORPORATE_ACTION_ADJUSTMENT_ACTIONS_OPTION,
    resolutions_file: Path = CORPORATE_ACTION_ADJUSTMENT_RESOLUTIONS_OPTION,
    data_dir: Path = CORPORATE_ACTION_ADJUSTMENT_DATA_OPTION,
    baseline_provider: str = typer.Option(
        "tejhq", "--baseline-provider", help="Existing symbol-partitioned baseline provider"
    ),
    candidate_provider: str = typer.Option(
        "nse_cm_all_series", "--candidate-provider",
        help="Series-aware date-partitioned provider to compare",
    ),
    output_dir: Path = CORPORATE_ACTION_COMPARISON_OUTPUT_OPTION,
) -> None:
    """Compare corporate-action audit coverage across two market-data providers."""
    if not actions_file.exists():
        raise typer.BadParameter(f"Corporate-actions file not found: {actions_file}")
    if not resolutions_file.exists():
        raise typer.BadParameter(f"Identity resolutions file not found: {resolutions_file}")
    if not data_dir.exists():
        raise typer.BadParameter(f"Market data directory not found: {data_dir}")
    summary = run_corporate_action_adjustment_comparison(
        actions_file, resolutions_file, data_dir, output_dir,
        baseline_provider, candidate_provider,
    )
    print("[bold]Corporate-action provider comparison[/bold]")
    print(f"Compared events: {summary['total_compared_events']}")
    print(f"Baseline statuses: {summary['baseline_audit_status_counts']}")
    print(f"Candidate statuses: {summary['candidate_audit_status_counts']}")
    print(f"Newly ready for review: {summary['newly_ready_for_review']}")
    print(f"Status transitions: {summary['status_transitions']}")
    print(f"Comparison: {output_dir / 'provider_comparison.csv'}")
    print("[yellow]Price-ratio deviations remain diagnostic only; no provider prices are mixed.[/yellow]")


@app.command("build-adjusted-returns")
def build_adjusted_returns_command(
    actions_file: Path = ADJUSTED_RETURN_ACTIONS_OPTION,
    resolutions_file: Path = ADJUSTED_RETURN_RESOLUTIONS_OPTION,
    data_dir: Path = ADJUSTED_RETURN_DATA_DIR_OPTION,
    provider: str = typer.Option(
        "tejhq", help="Raw provider name; MVP supports tejhq"
    ),
    symbol: str | None = typer.Option(
        None, help="Optional single symbol; omit to build all datasets"
    ),
    series: str = typer.Option("EQ", help="Exchange series to derive"),
    as_of: str | None = typer.Option(
        None, help="Optional as-of date YYYY-MM-DD"
    ),
    output_dir: Path = ADJUSTED_RETURN_OUTPUT_OPTION,
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Replace existing derived outputs after explicit approval",
    ),
) -> None:
    """Build split/bonus-adjusted prices and close returns from raw bars."""
    if not actions_file.exists():
        raise typer.BadParameter(f"Corporate-actions file not found: {actions_file}")
    if not resolutions_file.exists():
        raise typer.BadParameter(
            f"Identity-resolutions file not found: {resolutions_file}"
        )
    try:
        result = build_provider_adjusted_returns(
            actions_file,
            resolutions_file,
            data_dir,
            output_dir,
            provider=provider,
            symbol=symbol,
            series=series.upper(),
            as_of_date=date.fromisoformat(as_of) if as_of else None,
            overwrite=overwrite,
        )
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    summary_path = output_dir / "summary.json"
    write_adjusted_return_summary(result, summary_path)
    print("[bold]Adjusted prices and returns[/bold]")
    print(f"Symbols: {result.summary['symbols']}")
    print(f"Rows: {result.summary['rows']}")
    print(f"Share-count actions: {result.summary['share_count_actions']}")
    print(f"Summary: {summary_path}")


@app.command("audit-swing-calendar")
def audit_swing_calendar_command(
    start: Annotated[str, typer.Option(help="First civil date (YYYY-MM-DD)")],
    end: Annotated[str, typer.Option(help="Last civil date (YYYY-MM-DD)")],
    output_file: Annotated[Path, typer.Option(help="New report JSON file")],
    calendar_file: Annotated[
        Path | None, typer.Option(help="Independently supplied NSE CM calendar CSV")
    ] = None,
    data_dir: Path = POINT_IN_TIME_DATA_DIR_OPTION,
) -> None:
    """Reconcile the swing calendar without evaluating instruments or returns."""
    try:
        result = audit_swing_calendar(
            data_dir, date.fromisoformat(start), date.fromisoformat(end), calendar_file
        )
        write_swing_calendar_audit(result, output_file)
    except (OSError, ValueError, csv.Error) as exc:
        raise typer.BadParameter(str(exc)) from exc
    print(f"Verdict: {result['verdict']}; report: {output_file}")
    if result["verdict"] == VERDICT_BLOCKED:
        raise typer.Exit(code=1)


@app.command("audit-swing-evidence")
def audit_swing_evidence_command(
    start: Annotated[str, typer.Option(help="First civil date (YYYY-MM-DD)")],
    end: Annotated[str, typer.Option(help="Last civil date (YYYY-MM-DD)")],
    output_file: Annotated[Path, typer.Option(help="New report JSON file")],
    calendar_file: Annotated[Path | None, typer.Option(help="Independent calendar CSV")] = None,
    evidence_file: Annotated[Path | None, typer.Option(help="Local evidence manifest JSON")] = None,
    instrument_class_file: Annotated[
        Path | None, typer.Option(help="Optional qualified canonical instrument-class CSV")
    ] = None,
    prospective: Annotated[bool, typer.Option(help="Require contemporaneous capture receipts")] = (
        False
    ),
    status_file: Path = POINT_IN_TIME_STATUS_INPUT_OPTION,
    data_dir: Path = POINT_IN_TIME_DATA_DIR_OPTION,
) -> None:
    """Audit swing evidence and record blockers without evaluating returns."""
    try:
        result = audit_swing_evidence(
            data_dir,
            status_file,
            date.fromisoformat(start),
            date.fromisoformat(end),
            calendar_file=calendar_file,
            evidence_file=evidence_file,
            instrument_class_file=instrument_class_file,
            mode="prospective" if prospective else "historical",
        )
        write_swing_evidence_audit(result, output_file)
    except (OSError, ValueError, csv.Error, PolarsError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    print(f"Verdict: {result['verdict']}; report: {output_file}")
    if result["verdict"] == VERDICT_BLOCKED:
        raise typer.Exit(code=1)


@app.command("build-research-inputs-eq-panel")
def build_research_inputs_eq_panel_command(
    start: str = typer.Option(..., help="First after-close decision date (YYYY-MM-DD)"),
    end: str = typer.Option(..., help="Last after-close decision date (YYYY-MM-DD)"),
    status_file: Path = POINT_IN_TIME_STATUS_INPUT_OPTION,
    actions_file: Path = ADJUSTED_RETURN_ACTIONS_OPTION,
    resolutions_file: Path = ADJUSTED_RETURN_RESOLUTIONS_OPTION,
    data_dir: Path = POINT_IN_TIME_DATA_DIR_OPTION,
    expected_sessions_file: Path | None = RESEARCH_INPUT_EXPECTED_SESSIONS_OPTION,
    output_dir: Path = RESEARCH_INPUT_OUTPUT_OPTION,
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Replace existing derived research evidence after explicit approval",
    ),
) -> None:
    """Build exact-identity EQ inputs and strict preflight coverage evidence."""
    for label, path in (
        ("Security-status observations", status_file),
        ("Corporate-actions", actions_file),
        ("Identity-resolutions", resolutions_file),
    ):
        if not path.exists():
            raise typer.BadParameter(f"{label} file not found: {path}")
    if expected_sessions_file is not None and not expected_sessions_file.exists():
        raise typer.BadParameter(
            f"Expected sessions file not found: {expected_sessions_file}"
        )
    try:
        result = build_eq_research_inputs(
            status_file,
            actions_file,
            resolutions_file,
            data_dir,
            output_dir,
            date.fromisoformat(start),
            date.fromisoformat(end),
            expected_session_dates=(
                read_expected_session_dates(expected_sessions_file)
                if expected_sessions_file is not None
                else None
            ),
            overwrite=overwrite,
        )
    except (
        FileNotFoundError,
        FileExistsError,
        ResearchInputPreflightError,
        ValueError,
    ) as exc:
        raise typer.BadParameter(str(exc)) from exc
    print("[bold]EQ research inputs preflight[/bold]")
    print(f"Rows: {result.summary['rows']}")
    print(f"Decision dates: {len(result.summary['decision_dates'])}")
    print(f"Applied actions: {len(result.summary['applied_action_ids'])}")
    print(f"Panel: {result.output_path}")
    print(f"Summary: {output_dir / 'summary.json'}")


@app.command("reconcile")
def reconcile(
    data_dir: Path = DATA_DIR_OPTION,
    left_provider: str = typer.Option("tejhq", help="First provider directory name"),
    right_provider: str = typer.Option("nse_bhavcopy", help="Second provider directory name"),
    output_dir: Path = RECONCILIATION_OUTPUT_OPTION,
    absolute_tolerance: float = typer.Option(0.01, help="Absolute price tolerance in INR"),
    relative_tolerance: float = typer.Option(1e-6, help="Relative price tolerance"),
    max_lag_days: int = typer.Option(4, help="Calendar-day lag allowed for freshness"),
    start: str | None = typer.Option(None, help="Optional comparison start date YYYY-MM-DD"),
    end: str | None = typer.Option(None, help="Optional comparison end date YYYY-MM-DD"),
) -> None:
    """Compare shared-symbol OHLCV and report universe coverage separately."""
    summary, _ = reconcile_providers(
        data_dir, left_provider, right_provider, output_dir,
        absolute_tolerance, relative_tolerance, max_lag_days,
        date.fromisoformat(start) if start else None,
        date.fromisoformat(end) if end else None,
    )
    print("[bold]Reconciliation[/bold]")
    print(f"Compared rows (shared symbols): {summary['compared_rows']}")
    print(f"Matching rows: {summary['matching_rows']}")
    print(f"OHLCV issue rows: {summary['issue_rows']}")
    print(f"Shared symbols: {summary['coverage']['common_symbols']}")
    print(f"Only in {left_provider}: {summary['coverage']['left_only_symbols']} symbols")
    print(f"Only in {right_provider}: {summary['coverage']['right_only_symbols']} symbols")
    for status, count in summary["issue_counts"].items():
        print(f"  {status}: {count}")
    for provider, stats in summary["freshness"].items():
        freshness = "STALE" if stats["stale"] else "fresh"
        print(
            f"  {provider}: latest={stats['latest_date']}, "
            f"lag={stats['lag_calendar_days_vs_latest_source']} days ({freshness})"
        )
    print(f"Detailed issues: {output_dir / 'issues.parquet'}")
    print(f"Summary: {output_dir / 'summary.json'}")


@app.command("resolve-instruments")
def resolve_instruments(
    symbols_file: Path = SYMBOLS_FILE_OPTION,
    output: Path = OUTPUT_FILE_OPTION,
) -> None:
    """Resolve configured NSE symbols to current Upstox instrument keys."""
    token = os.environ.get("UPSTOX_ACCESS_TOKEN")
    if not token:
        raise typer.BadParameter("Set UPSTOX_ACCESS_TOKEN in your environment")
    symbols = _read_symbols(symbols_file)
    provider = UpstoxHistoricalProvider(token)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["symbol", "instrument_key"])
        writer.writeheader()
        for symbol in symbols:
            key = provider.resolve_equity_instrument_key(symbol)
            writer.writerow({"symbol": symbol, "instrument_key": key})
            print(f"[green]OK[/green] {symbol}: {key}")
    print(f"[bold green]Wrote:[/bold green] {output}")


@app.command()
def ingest(
    start: str = typer.Option(..., help="Start date inclusive (YYYY-MM-DD)"),
    end: str = typer.Option(..., help="End date inclusive (YYYY-MM-DD)"),
    instruments: Path = INSTRUMENTS_OPTION,
    data_dir: Path = DATA_DIR_OPTION,
) -> None:
    """Fetch daily OHLCV data from Upstox and persist validated Parquet files."""
    token = os.environ.get("UPSTOX_ACCESS_TOKEN")
    if not token:
        raise typer.BadParameter("Set UPSTOX_ACCESS_TOKEN in your environment")
    if not instruments.exists():
        raise typer.BadParameter(
            f"{instruments} not found. Run 'ieal resolve-instruments' to create it."
        )

    mapping: dict[str, str] = {}
    with instruments.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            symbol = (row.get("symbol") or "").strip().upper()
            key = (row.get("instrument_key") or "").strip()
            if symbol and key:
                mapping[symbol] = key
    if not mapping:
        raise typer.BadParameter("No instrument mappings found in CSV")

    provider = UpstoxHistoricalProvider(token)
    results = ingest_symbols(
        provider, mapping, date.fromisoformat(start), date.fromisoformat(end), data_dir,
        on_result=lambda symbol, path, rows: print(
            f"[green]OK[/green] {symbol}: {rows} rows -> {path}"
        ),
    )
    print(f"[bold green]Completed:[/bold green] {len(results)} symbol datasets")


@app.command("audit-nse-cm-quality")
def audit_nse_cm_quality_command(
    data_dir: Path = NSE_CM_DATA_DIR_OPTION,
    archive_dir: Path = NSE_CM_ARCHIVE_DIR_OPTION,
    output_dir: Path = NSE_CM_QUALITY_OUTPUT_OPTION,
) -> None:
    """Audit NSE CM all-series Parquet coverage and source integrity."""
    summary = run_nse_cm_quality_audit(data_dir, archive_dir, output_dir)
    print("[bold]NSE CM all-series data-quality audit[/bold]")
    print(
        f"Parquet files: {summary['parquet_files_read']} / "
        f"{summary['parquet_files_found']}"
    )
    print(f"Rows: {summary['rows']}")
    print(
        f"Dates: {summary['distinct_observed_dates']} "
        f"({summary['first_observation']} through {summary['last_observation']})"
    )
    print(
        f"Symbols: {summary['distinct_symbols']}; ISINs: {summary['distinct_isins']}; "
        f"series: {summary['distinct_series']}"
    )
    print(f"Rows with warnings: {summary['rows_with_warnings']}")
    print(
        "Exact-date identity conflicts: "
        f"{summary['exact_date_symbol_series_isin_conflicts']}"
    )
    print(f"Integrity issues: {summary['integrity_issue_count']}")
    print(f"Reports: {output_dir}")


@app.command("run-exp-001")
def run_exp_001_command(
    panel_dir: Annotated[Path, typer.Option()] = Path("data/research_inputs/exp_001"),
    config: Annotated[Path, typer.Option()] = Path("config/experiment_001.toml"),
    output_dir: Annotated[Path, typer.Option()] = Path(
        "experiments/exp_001_momentum_volume/results_v2"
    ),
    status_file: Path = POINT_IN_TIME_STATUS_INPUT_OPTION,
    actions_file: Path = ADJUSTED_RETURN_ACTIONS_OPTION,
    resolutions_file: Path = ADJUSTED_RETURN_RESOLUTIONS_OPTION,
    data_dir: Path = POINT_IN_TIME_DATA_DIR_OPTION,
    archive_dir: Path = NSE_CM_ARCHIVE_DIR_OPTION,
) -> None:
    """Run the integrity gate, replay EXP-001, and publish a fresh results bundle."""
    from indian_equity_ai.research.experiment_001 import run_experiment

    try:
        result = run_experiment(
            config, panel_dir, output_dir, data_dir=data_dir, archive_dir=archive_dir,
            status_path=status_file, actions_path=actions_file, resolutions_path=resolutions_file,
        )
    except (OSError, ValueError, KeyError, TypeError, PolarsError) as exc:
        typer.echo(f"EXP-001 aborted: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    print(f"EXP-001: {result['holding_periods']} periods; report: {output_dir / 'report.md'}")


@app.command("run-exp-002")
def run_exp_002_command(
    expected_sessions: Annotated[Path, typer.Option(help="Independent NSE CM session calendar")],
    panel_dir: Annotated[Path, typer.Option()] = Path("data/research_inputs/exp_002"),
    output_dir: Annotated[Path, typer.Option()] = Path("data/experiments/exp_002_v1"),
    status_file: Path = POINT_IN_TIME_STATUS_INPUT_OPTION,
    actions_file: Path = ADJUSTED_RETURN_ACTIONS_OPTION,
    resolutions_file: Path = ADJUSTED_RETURN_RESOLUTIONS_OPTION,
    data_dir: Path = POINT_IN_TIME_DATA_DIR_OPTION,
    archive_dir: Path = NSE_CM_ARCHIVE_DIR_OPTION,
) -> None:
    """Run the fixed, full EXP-002 holdout under a fresh integrity gate."""
    from indian_equity_ai.research.experiment_002 import run_experiment

    try:
        result = run_experiment(
            expected_sessions, panel_dir, output_dir, data_dir=data_dir, archive_dir=archive_dir,
            status_path=status_file, actions_path=actions_file, resolutions_path=resolutions_file,
        )
    except (OSError, ValueError, KeyError, TypeError, PolarsError) as exc:
        typer.echo(f"EXP-002 aborted: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    print(f"EXP-002: {result['blocks']} blocks; report: {output_dir / 'report.md'}")


@app.command("verify-research-integrity")
def verify_research_integrity_command(
    start: str = typer.Option(
        "2025-12-18",
        help="First after-close decision date in the real-data sample",
    ),
    end: str = typer.Option(
        "2025-12-22",
        help="Last after-close decision date in the real-data sample",
    ),
    status_file: Path = POINT_IN_TIME_STATUS_INPUT_OPTION,
    actions_file: Path = ADJUSTED_RETURN_ACTIONS_OPTION,
    resolutions_file: Path = ADJUSTED_RETURN_RESOLUTIONS_OPTION,
    data_dir: Path = POINT_IN_TIME_DATA_DIR_OPTION,
    archive_dir: Path = NSE_CM_ARCHIVE_DIR_OPTION,
    output_dir: Path = RESEARCH_INTEGRITY_OUTPUT_OPTION,
) -> None:
    """Run the one-shot unit, provenance, rebuild, and action-boundary gate."""
    try:
        result = run_research_integrity_gate(
            data_dir=data_dir,
            archive_dir=archive_dir,
            status_path=status_file,
            actions_path=actions_file,
            resolutions_path=resolutions_file,
            output_dir=output_dir,
            sample_start=date.fromisoformat(start),
            sample_end=date.fromisoformat(end),
        )
    except (ResearchIntegrityError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc

    verdict = str(result["verdict"])
    colour = "green" if verdict == "PASS" else "yellow" if verdict != VERDICT_FAIL else "red"
    print(f"[bold {colour}]Verdict: {verdict}[/bold {colour}]")
    for check in result["checks"]:
        mark = "[green]PASS[/green]" if check["passed"] else "[red]FAIL[/red]"
        if check["warning"]:
            mark = "[yellow]WARN[/yellow]"
        print(f"{mark} {check['name']}: {check['detail']}")
    print(f"Report: {output_dir / 'summary.json'}")
    if verdict == VERDICT_FAIL:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
