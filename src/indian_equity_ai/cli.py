"""Command-line entry point."""

import csv
import os
import time
from datetime import date, timedelta
from pathlib import Path

import typer
from rich import print

from indian_equity_ai.data_quality.reconciliation import reconcile_providers
from indian_equity_ai.ingestion.nse_bhavcopy import fetch_nse_bhavcopy
from indian_equity_ai.ingestion.nse_calendar import is_nse_session_candidate
from indian_equity_ai.ingestion.nse_corporate_actions import (
    read_nse_corporate_actions_csv,
    write_canonical_corporate_actions_csv,
)
from indian_equity_ai.ingestion.pipeline import ingest_symbols
from indian_equity_ai.ingestion.storage import write_symbol_dataset
from indian_equity_ai.ingestion.tejhq import TejHQHistoricalProvider
from indian_equity_ai.ingestion.upstox import UpstoxHistoricalProvider

app = typer.Typer(help="Indian Equity AI Lab research tools.")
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


if __name__ == "__main__":
    app()
