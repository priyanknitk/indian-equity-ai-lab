"""Orchestrate provider fetch, validation, and persistence."""

from collections.abc import Callable
from datetime import date
from pathlib import Path

import polars as pl

from indian_equity_ai.data_quality.validation import validate_ohlcv
from indian_equity_ai.ingestion.storage import write_symbol_dataset


def ingest_symbols(
    provider,
    instruments: dict[str, str],
    start: date,
    end: date,
    data_dir: Path,
    on_result: Callable[[str, Path, int], None] | None = None,
) -> list[Path]:
    """Fetch and persist configured symbols. Mapping values are provider-specific IDs."""
    if start > end:
        raise ValueError("start must be on or before end")
    outputs = []
    for symbol, instrument_id in instruments.items():
        frame: pl.DataFrame = provider.fetch_daily(
            symbol, start, end, provider_instrument_id=instrument_id
        )
        if frame.is_empty():
            raise ValueError(f"Provider returned no daily bars for {symbol}")
        validate_ohlcv(frame)
        path = write_symbol_dataset(
            frame, data_dir, provider.name, symbol, start.isoformat(), end.isoformat()
        )
        outputs.append(path)
        if on_result:
            on_result(symbol, path, frame.height)
    return outputs
