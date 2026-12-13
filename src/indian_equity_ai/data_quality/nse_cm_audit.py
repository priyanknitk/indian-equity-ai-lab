"""Read-only integrity and coverage audit for NSE CM all-series datasets."""

import hashlib
import json
from pathlib import Path

import polars as pl

PROVIDER = "nse_cm_all_series"
REQUIRED_COLUMNS = {
    "date", "symbol", "series", "isin", "open", "high", "low", "close",
    "volume", "source_generation", "source_archive_sha256", "validation_status",
    "validation_warnings", "source_file", "source_row_number",
}


class NseCmQualityAuditError(RuntimeError):
    """Raised when the NSE CM dataset cannot be audited safely."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_csv(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.write_csv(path)


def run_nse_cm_quality_audit(
    data_dir: Path,
    archive_dir: Path,
    output_dir: Path,
) -> dict[str, object]:
    """Audit normalized daily Parquet files and their manifests without mutation."""
    provider_dir = data_dir / f"provider={PROVIDER}" / "interval=1d"
    parquet_files = sorted(provider_dir.glob("year=*/date=*.parquet"))
    if not parquet_files:
        raise NseCmQualityAuditError(
            f"No NSE CM all-series Parquet files found under {provider_dir}"
        )

    frames: list[pl.DataFrame] = []
    manifest_rows: list[dict[str, object]] = []
    integrity_issues: list[dict[str, object]] = []
    for parquet_path in parquet_files:
        manifest_path = parquet_path.with_suffix(".manifest.json")
        if not manifest_path.is_file():
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "missing_manifest",
                "detail": str(manifest_path),
            })
            manifest: dict[str, object] = {}
        else:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                integrity_issues.append({
                    "date_file": parquet_path.name,
                    "issue": "invalid_manifest",
                    "detail": str(exc),
                })
                manifest = {}

        try:
            frame = pl.read_parquet(parquet_path)
        except Exception as exc:  # pragma: no cover - depends on local file corruption
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "unreadable_parquet",
                "detail": str(exc),
            })
            continue

        missing_columns = sorted(REQUIRED_COLUMNS - set(frame.columns))
        if missing_columns:
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "missing_columns",
                "detail": "|".join(missing_columns),
            })
            continue

        file_date = parquet_path.stem.removeprefix("date=")
        actual_rows = frame.height
        row_dates = frame.select(pl.col("date").cast(pl.String).unique()).to_series().to_list()
        if row_dates != [file_date]:
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "parquet_date_mismatch",
                "detail": f"filename={file_date};rows={row_dates}",
            })
        expected_rows = manifest.get("rows")
        if expected_rows is not None and int(expected_rows) != actual_rows:
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "manifest_row_count_mismatch",
                "detail": f"manifest={expected_rows};parquet={actual_rows}",
            })
        actual_warning_rows = frame.filter(
            pl.col("validation_status") == "warning"
        ).height
        expected_warning_rows = manifest.get("warning_rows")
        if (
            expected_warning_rows is not None
            and int(expected_warning_rows) != actual_warning_rows
        ):
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "manifest_warning_count_mismatch",
                "detail": (
                    f"manifest={expected_warning_rows};parquet={actual_warning_rows}"
                ),
            })
        actual_conflict_rows = frame.filter(
            pl.col("validation_status") == "conflict"
        ).height
        expected_conflict_rows = manifest.get("conflict_rows")
        if (
            expected_conflict_rows is not None
            and int(expected_conflict_rows) != actual_conflict_rows
        ):
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "manifest_conflict_count_mismatch",
                "detail": (
                    f"manifest={expected_conflict_rows};parquet={actual_conflict_rows}"
                ),
            })

        target_sha = manifest.get("target_sha256")
        actual_sha = _sha256(parquet_path)
        if target_sha and target_sha != actual_sha:
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "parquet_sha256_mismatch",
                "detail": f"manifest={target_sha};actual={actual_sha}",
            })

        manifest_date = str(manifest.get("trading_date") or "")
        if manifest_date and manifest_date != file_date:
            integrity_issues.append({
                "date_file": parquet_path.name,
                "issue": "manifest_date_mismatch",
                "detail": f"manifest={manifest_date};filename={file_date}",
            })

        source_file = str(manifest.get("source_file") or "")
        if source_file:
            archive_path = (
                archive_dir / f"year={file_date[:4]}" / f"month={int(file_date[5:7]):02d}"
                / f"day={int(file_date[8:10]):02d}" / source_file
            )
            if archive_path.is_file():
                archive_sha = _sha256(archive_path)
                expected_archive_sha = manifest.get("source_archive_sha256")
                if expected_archive_sha and archive_sha != expected_archive_sha:
                    integrity_issues.append({
                        "date_file": parquet_path.name,
                        "issue": "archive_sha256_mismatch",
                        "detail": f"manifest={expected_archive_sha};actual={archive_sha}",
                    })
            else:
                integrity_issues.append({
                    "date_file": parquet_path.name,
                    "issue": "archive_not_found",
                    "detail": str(archive_path),
                })

        manifest_rows.append({
            "date": file_date,
            "rows": actual_rows,
            "source_generation": str(manifest.get("source_generation") or ""),
            "warning_rows_manifest": int(manifest.get("warning_rows") or 0),
            "conflict_rows_manifest": int(manifest.get("conflict_rows") or 0),
            "manifest_present": manifest_path.is_file(),
        })
        frames.append(frame)

    if not frames:
        raise NseCmQualityAuditError(
            "No readable Parquet files with the required schema were found"
        )

    market = pl.concat(frames, how="diagonal_relaxed")
    total_rows = market.height
    if "validation_warnings" not in market.columns:
        raise NseCmQualityAuditError("validation_warnings column is required")

    warning_rows = market.filter(
        pl.col("validation_warnings").fill_null("") != ""
    ).select(
        "date", "symbol", "series", "isin", "source_generation",
        "source_file", "source_row_number", "validation_status", "validation_warnings",
    )
    warning_detail = (
        warning_rows
        .with_columns(
            pl.col("validation_warnings").fill_null("").str.split("|").alias("warning")
        )
        .explode("warning")
        .filter(pl.col("warning") != "")
        .group_by("warning")
        .agg(pl.len().alias("occurrences"))
        .sort("warning")
    )
    warning_rows_output = warning_rows.with_columns(
        pl.col("validation_warnings").alias("warning")
    )

    series_coverage = (
        market.group_by("series")
        .agg(
            pl.len().alias("rows"),
            pl.col("symbol").n_unique().alias("distinct_symbols"),
            pl.col("isin").drop_nulls().n_unique().alias("distinct_isins"),
            pl.col("date").min().alias("first_observation"),
            pl.col("date").max().alias("last_observation"),
            pl.col("date").n_unique().alias("observed_sessions"),
            (pl.col("isin").is_null()).sum().alias("rows_without_isin"),
            (pl.col("validation_status") == "conflict").sum().alias("conflict_rows"),
            (pl.col("validation_warnings").fill_null("") != "").sum().alias("warning_rows"),
        )
        .sort("series")
    )

    exact_date_conflicts = (
        market.filter(pl.col("isin").is_not_null())
        .group_by(["date", "symbol", "series"])
        .agg(
            pl.col("isin").n_unique().alias("distinct_isins"),
            pl.col("isin").unique().sort().list.join("|").alias("isins"),
            pl.len().alias("rows"),
        )
        .filter(pl.col("distinct_isins") > 1)
        .sort(["date", "symbol", "series"])
    )

    # These are descriptive mapping counts, not inferred validity intervals.
    symbol_mapping_counts = (
        market.filter(pl.col("isin").is_not_null())
        .group_by(["symbol", "series"])
        .agg(
            pl.col("isin").n_unique().alias("distinct_isins_over_period"),
            pl.col("date").min().alias("first_observation"),
            pl.col("date").max().alias("last_observation"),
        )
        .filter(pl.col("distinct_isins_over_period") > 1)
        .sort(["symbol", "series"])
    )

    status_counts = {
        str(row["validation_status"]): int(row["len"])
        for row in market.group_by("validation_status").len().to_dicts()
    }
    source_counts = {
        str(row["source_generation"]): int(row["len"])
        for row in market.group_by("source_generation").len().to_dicts()
    }
    dates = market.select(
        pl.col("date").min().alias("first"),
        pl.col("date").max().alias("last"),
    ).row(0)
    manifest_frame = pl.DataFrame(manifest_rows) if manifest_rows else pl.DataFrame()
    manifest_warning_total = (
        int(manifest_frame["warning_rows_manifest"].sum())
        if "warning_rows_manifest" in manifest_frame.columns else 0
    )
    manifest_conflict_total = (
        int(manifest_frame["conflict_rows_manifest"].sum())
        if "conflict_rows_manifest" in manifest_frame.columns else 0
    )

    summary: dict[str, object] = {
        "schema_version": 1,
        "provider": PROVIDER,
        "data_directory": str(provider_dir),
        "archive_directory": str(archive_dir),
        "output_directory": str(output_dir),
        "parquet_files_found": len(parquet_files),
        "parquet_files_read": len(frames),
        "rows": total_rows,
        "distinct_symbols": market["symbol"].n_unique(),
        "distinct_isins": market["isin"].drop_nulls().n_unique(),
        "distinct_series": market["series"].n_unique(),
        "distinct_observed_dates": market["date"].n_unique(),
        "first_observation": str(dates[0]),
        "last_observation": str(dates[1]),
        "validation_status_counts": status_counts,
        "source_generation_row_counts": source_counts,
        "rows_with_warnings": warning_rows.height,
        "warning_occurrences": (
            int(warning_detail["occurrences"].sum()) if warning_detail.height else 0
        ),
        "manifest_warning_rows_total": manifest_warning_total,
        "manifest_conflict_rows_total": manifest_conflict_total,
        "exact_date_symbol_series_isin_conflicts": exact_date_conflicts.height,
        "symbol_series_with_multiple_isins_over_period": symbol_mapping_counts.height,
        "integrity_issue_count": len(integrity_issues),
        "series": series_coverage.to_dicts(),
        "warning_types": warning_detail.to_dicts(),
        "integrity_issues": integrity_issues,
        "policy": {
            "raw_data_modified": False,
            "validity_intervals_inferred": False,
            "missing_dates_treated_as_delisting": False,
            "symbol_changes_over_time_treated_as_conflicts": False,
            "multiple_isins_over_period_are_descriptive_only": True,
        },
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    _write_csv(series_coverage, output_dir / "series_coverage.csv")
    _write_csv(warning_rows_output, output_dir / "warning_rows.csv")
    _write_csv(warning_detail, output_dir / "warning_types.csv")
    _write_csv(exact_date_conflicts, output_dir / "exact_date_identity_conflicts.csv")
    _write_csv(symbol_mapping_counts, output_dir / "symbol_series_multiple_isins.csv")
    _write_csv(
        pl.DataFrame(integrity_issues) if integrity_issues else pl.DataFrame(
            schema={"date_file": pl.String, "issue": pl.String, "detail": pl.String}
        ),
        output_dir / "integrity_issues.csv",
    )
    return summary
