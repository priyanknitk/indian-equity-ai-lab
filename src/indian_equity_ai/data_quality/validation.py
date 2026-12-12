"""Basic OHLCV schema and sanity checks."""

import polars as pl

REQUIRED_COLUMNS = {"date", "symbol", "open", "high", "low", "close", "volume"}


def validate_ohlcv(frame: pl.DataFrame) -> None:
    missing = REQUIRED_COLUMNS.difference(frame.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    if frame.is_empty():
        raise ValueError("OHLCV dataset is empty")
    if frame.select(pl.any_horizontal(
        pl.col("high") < pl.col("low"),
        pl.col("high") < pl.col("open"),
        pl.col("high") < pl.col("close"),
        pl.col("low") > pl.col("open"),
        pl.col("low") > pl.col("close"),
        pl.col("volume") < 0,
    ).any()).item():
        raise ValueError("OHLCV sanity check failed")
    if frame.select(pl.struct(["date", "symbol"]).is_duplicated().any()).item():
        raise ValueError("Duplicate date/symbol rows found")
