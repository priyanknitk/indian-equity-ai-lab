from datetime import date

import polars as pl
import pytest

from indian_equity_ai.data_quality.validation import validate_ohlcv


def sample_frame() -> pl.DataFrame:
    return pl.DataFrame({
        "date": [date(2025, 1, 2)],
        "symbol": ["RELIANCE"],
        "open": [100.0],
        "high": [105.0],
        "low": [98.0],
        "close": [103.0],
        "volume": [1000],
    })


def test_valid_ohlcv_passes() -> None:
    validate_ohlcv(sample_frame())


def test_invalid_high_low_fails() -> None:
    frame = sample_frame().with_columns(pl.lit(95.0).alias("high"))
    with pytest.raises(ValueError, match="sanity"):
        validate_ohlcv(frame)


def test_missing_column_fails() -> None:
    frame = sample_frame().drop("volume")
    with pytest.raises(ValueError, match="Missing"):
        validate_ohlcv(frame)
