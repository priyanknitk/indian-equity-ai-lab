"""Canonical OHLCV schema and sanity checks."""

import polars as pl

REQUIRED_COLUMNS = {"date", "symbol", "open", "high", "low", "close", "volume"}
PRICE_COLUMNS = ["open", "high", "low", "close"]


def validate_ohlcv(frame: pl.DataFrame) -> None:
    missing = REQUIRED_COLUMNS.difference(frame.columns)
    if missing:
        raise ValueError(f"Missing required columns: {sorted(missing)}")
    if frame.is_empty():
        raise ValueError("OHLCV dataset is empty")

    null_checks = [pl.col(column).is_null() for column in REQUIRED_COLUMNS]
    if frame.select(pl.any_horizontal(*null_checks).any()).item():
        raise ValueError("OHLCV dataset contains null values")
    finite_checks = [pl.col(column).is_finite() for column in PRICE_COLUMNS]
    if frame.select((~pl.all_horizontal(*finite_checks)).any()).item():
        raise ValueError("OHLCV prices must be finite")
    if frame.select(
        pl.any_horizontal(
            pl.col("open") <= 0, pl.col("high") <= 0,
            pl.col("low") <= 0, pl.col("close") <= 0,
            pl.col("volume") < 0,
        ).any()
    ).item():
        raise ValueError("OHLCV prices must be positive and volume non-negative")
    if frame.select(
        pl.any_horizontal(
            pl.col("high") < pl.col("low"),
            pl.col("high") < pl.col("open"),
            pl.col("high") < pl.col("close"),
            pl.col("low") > pl.col("open"),
            pl.col("low") > pl.col("close"),
        ).any()
    ).item():
        raise ValueError("OHLCV price range is inconsistent")
    if frame.select(pl.struct(["date", "symbol"]).is_duplicated().any()).item():
        raise ValueError("Duplicate date/symbol rows found")
    if frame.select(pl.col("symbol").str.len_chars().eq(0).any()).item():
        raise ValueError("Symbol must not be empty")
