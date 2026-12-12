"""Local Parquet persistence and provenance manifests."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from indian_equity_ai.data_quality.validation import validate_ohlcv


def write_symbol_dataset(
    frame: pl.DataFrame,
    root: Path,
    provider: str,
    symbol: str,
    start_date: str,
    end_date: str,
) -> Path:
    """Upsert one symbol's bars into a Parquet file and write a provenance manifest."""
    validate_ohlcv(frame)
    safe_symbol = "".join(c for c in symbol.upper() if c.isalnum() or c in "-_")
    if not safe_symbol:
        raise ValueError("Invalid symbol for dataset path")

    target_dir = root / f"provider={provider}" / "interval=1d"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"symbol={safe_symbol}.parquet"

    if target.exists():
        existing = pl.read_parquet(target)
        combined = pl.concat([existing, frame], how="vertical_relaxed")
        combined = combined.unique(subset=["date", "symbol"], keep="last").sort("date")
    else:
        combined = frame.sort("date")

    validate_ohlcv(combined)
    temporary = target.with_suffix(".parquet.tmp")
    combined.write_parquet(temporary, compression="zstd")
    os.replace(temporary, target)

    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    manifest = {
        "schema_version": 1,
        "provider": provider,
        "symbol": symbol.upper(),
        "interval": "1d",
        "requested_start": start_date,
        "requested_end": end_date,
        "rows": combined.height,
        "first_date": str(combined["date"].min()),
        "last_date": str(combined["date"].max()),
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
        "sha256": digest,
        "price_adjustment": "provider-defined; do not assume adjusted prices",
    }
    manifest_path = target.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return target
