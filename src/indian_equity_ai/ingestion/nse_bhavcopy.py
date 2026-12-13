"""Direct NSE daily Bhavcopy download and normalization."""

import zipfile
from datetime import date
from io import BytesIO, StringIO

import httpx
import polars as pl

from indian_equity_ai.data_quality.validation import validate_ohlcv
from indian_equity_ai.ingestion.providers import CANONICAL_COLUMNS_WITH_IDENTITY

NSE_URL = (
    "https://nsearchives.nseindia.com/content/cm/"
    "BhavCopy_NSE_CM_0_0_0_{date}_F_0000.csv.zip"
)
NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}


def fetch_nse_bhavcopy(trading_date: date, timeout: float = 45.0) -> pl.DataFrame:
    """Fetch one official NSE CM-UDiFF Bhavcopy and return canonical EQ OHLCV."""
    if trading_date < date(2024, 7, 8):
        raise ValueError(
            "Direct downloader currently supports CM-UDiFF files from 2024-07-08 onward; "
            "use TejHQ for earlier history."
        )
    url = NSE_URL.format(date=trading_date.strftime("%Y%m%d"))
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=NSE_HEADERS) as client:
        response = client.get(url)
        if response.status_code == 404:
            raise FileNotFoundError(f"No NSE Bhavcopy found for {trading_date}")
        response.raise_for_status()

    try:
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
            if not csv_names:
                raise ValueError("NSE Bhavcopy ZIP contains no CSV file")
            raw = archive.read(csv_names[0]).decode("utf-8-sig")
    except zipfile.BadZipFile as exc:
        raise ValueError("NSE returned an invalid Bhavcopy ZIP") from exc

    source = pl.read_csv(StringIO(raw), infer_schema_length=0, null_values=["", " "])
    mapping = {
        "TradDt": "date", "TckrSymb": "symbol", "SctySrs": "series",
        "OpnPric": "open", "HghPric": "high", "LwPric": "low",
        "ClsPric": "close", "TtlTradgVol": "volume",
    }
    missing = set(mapping) - set(source.columns)
    if missing:
        raise ValueError(f"Unrecognized NSE CM-UDiFF schema; missing {sorted(missing)}")

    optional_mapping = {
        "ISIN": "isin",
        "FinInstrmId": "exchange_instrument_id",
    }
    identity_columns = [
        (
            pl.col(source_column).cast(pl.String).str.strip_chars()
            if source_column in source.columns
            else pl.lit(None, dtype=pl.String)
        ).alias(target_column)
        for source_column, target_column in optional_mapping.items()
    ]
    normalized = (
        source.select(list(mapping)).rename(mapping).hstack(source.select(identity_columns))
    )

    frame = normalized.with_columns(
        pl.col("date").str.strptime(pl.Date, "%Y-%m-%d", strict=True),
        pl.col("symbol").str.strip_chars().str.to_uppercase(),
        pl.col("series").str.strip_chars(),
        pl.when(pl.col("isin").str.len_chars() > 0)
        .then(pl.col("isin").str.to_uppercase())
        .otherwise(pl.lit(None, dtype=pl.String))
        .alias("isin"),
        pl.when(pl.col("exchange_instrument_id").str.len_chars() > 0)
        .then(pl.col("exchange_instrument_id"))
        .otherwise(pl.lit(None, dtype=pl.String))
        .alias("exchange_instrument_id"),
        *[
            pl.col(column).cast(pl.Float64, strict=False)
            for column in ("open", "high", "low", "close")
        ],
        pl.col("volume").cast(pl.Int64, strict=False),
    ).filter(
        (pl.col("series") == "EQ") & (pl.col("date") == trading_date)
    ).select(CANONICAL_COLUMNS_WITH_IDENTITY).drop_nulls(
        subset=["date", "symbol", "open", "high", "low", "close", "volume"]
    ).unique(subset=["date", "symbol"]).sort("symbol")

    if frame.is_empty():
        raise ValueError(f"NSE Bhavcopy for {trading_date} contained no valid EQ rows")
    # Validate each row independently; bad exchange rows are excluded rather than
    # allowing one anomalous security to invalidate the entire market file.
    valid = []
    for row in frame.iter_rows(named=True):
        try:
            validate_ohlcv(pl.DataFrame([row]))
            valid.append(row)
        except ValueError:
            continue
    if not valid:
        raise ValueError(f"NSE Bhavcopy for {trading_date} had no valid OHLCV rows")
    return pl.DataFrame(valid).sort("symbol")
