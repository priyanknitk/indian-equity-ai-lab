"""Command-line entry point."""

import typer
from rich import print

app = typer.Typer(help="Indian Equity AI Lab research tools.")


@app.command()
def status() -> None:
    """Show the current scaffold status."""
    print("[bold]Indian Equity AI Lab[/bold] — scaffold initialized.")
    print("Next: implement and validate a licensed historical data provider.")


if __name__ == "__main__":
    app()
