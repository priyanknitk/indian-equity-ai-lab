"""Command-line entry point."""

import csv
import os
from datetime import date
from pathlib import Path

import typer
from rich import print

from indian_equity_ai.ingestion.pipeline import ingest_symbols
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


@app.command()
def status() -> None:
    """Show the current scaffold status."""
    print("[bold]Indian Equity AI Lab[/bold] — data foundation initialized.")
    print("Provider: Upstox Historical Candle API V3")
    print("Storage: local Parquet with JSON provenance manifests")


@app.command("resolve-instruments")
def resolve_instruments(
    symbols_file: Path = SYMBOLS_FILE_OPTION,
    output: Path = OUTPUT_FILE_OPTION,
) -> None:
    """Resolve configured NSE symbols to current Upstox instrument keys."""
    token = os.environ.get("UPSTOX_ACCESS_TOKEN")
    if not token:
        raise typer.BadParameter("Set UPSTOX_ACCESS_TOKEN in your environment")
    if not symbols_file.exists():
        raise typer.BadParameter(f"Symbols file not found: {symbols_file}")

    symbols = [
        line.strip().upper()
        for line in symbols_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not symbols:
        raise typer.BadParameter("No symbols found")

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
