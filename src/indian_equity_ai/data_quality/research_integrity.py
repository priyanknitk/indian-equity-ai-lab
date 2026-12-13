"""One-shot reproducibility and research-integrity validation."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

from indian_equity_ai.data_quality.nse_cm_audit import (
    run_nse_cm_quality_audit,
)
from indian_equity_ai.reference.corporate_action_adjustment_audit import (
    run_corporate_action_adjustment_comparison,
)
from indian_equity_ai.reference.research_inputs import build_eq_research_inputs

VERDICT_PASS = "PASS"
VERDICT_WARNINGS = "PASS_WITH_WARNINGS"
VERDICT_FAIL = "FAIL"
PROJECT_ROOT = Path(__file__).resolve().parents[3]


class ResearchIntegrityError(RuntimeError):
    """Raised when one-shot integrity validation cannot produce a verdict."""


@dataclass(frozen=True, slots=True)
class GateCheck:
    name: str
    passed: bool
    detail: str
    evidence: dict[str, object]
    warning: bool = False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _command_check(
    name: str, command: list[str], timeout: int = 600, *, env: dict[str, str] | None = None
) -> GateCheck:
    try:
        result = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return GateCheck(
            name=name,
            passed=False,
            detail=f"{type(exc).__name__}: {exc}",
            evidence={"command": command},
        )
    stdout = result.stdout.strip()
    stderr = result.stderr.strip()
    detail_lines = [line for line in (stdout + "\n" + stderr).splitlines() if line]
    return GateCheck(
        name=name,
        passed=result.returncode == 0,
        detail=detail_lines[-1] if detail_lines else f"exit={result.returncode}",
        evidence={
            "command": command,
            "exit_code": result.returncode,
            "stdout_tail": "\n".join(stdout.splitlines()[-20:]),
            "stderr_tail": "\n".join(stderr.splitlines()[-20:]),
        },
    )


def _quality_check(
    data_dir: Path, archive_dir: Path, output_dir: Path
) -> tuple[GateCheck, dict[str, object]]:
    try:
        summary = run_nse_cm_quality_audit(data_dir, archive_dir, output_dir)
    except Exception as exc:  # noqa: BLE001
        return (
            GateCheck(
                name="nse_cm_source_integrity",
                passed=False,
                detail=f"{type(exc).__name__}: {exc}",
                evidence={},
            ),
            {},
        )
    integrity_issues = int(summary["integrity_issue_count"])
    identity_conflicts = int(summary["exact_date_symbol_series_isin_conflicts"])
    validation_status = summary.get("validation_status_counts", {})
    source_conflicts = int(validation_status.get("conflict", 0))
    warnings = int(summary["rows_with_warnings"])
    passed = integrity_issues == 0 and identity_conflicts == 0 and source_conflicts == 0
    return (
        GateCheck(
            name="nse_cm_source_integrity",
            passed=passed,
            detail=(
                f"{summary['rows']} rows, {summary['parquet_files_read']} files, "
                f"{integrity_issues} integrity issues, "
                f"{identity_conflicts} identity conflicts, "
                f"{source_conflicts} source conflict rows"
            ),
            evidence={
                "rows": summary["rows"],
                "parquet_files_read": summary["parquet_files_read"],
                "integrity_issue_count": integrity_issues,
                "identity_conflict_count": identity_conflicts,
                "source_conflict_rows": source_conflicts,
                "warning_rows": warnings,
            },
            warning=passed and warnings > 0,
        ),
        summary,
    )


def _research_input_check(
    status_path: Path,
    actions_path: Path,
    resolutions_path: Path,
    data_dir: Path,
    output_dir: Path,
    sample_start: date,
    sample_end: date,
) -> tuple[GateCheck, dict[str, object], pl.DataFrame | None]:
    try:
        result = build_eq_research_inputs(
            status_path,
            actions_path,
            resolutions_path,
            data_dir,
            output_dir,
            sample_start,
            sample_end,
            overwrite=False,
        )
    except Exception as exc:  # noqa: BLE001
        return (
            GateCheck(
                name="research_input_rebuild",
                passed=False,
                detail=f"{type(exc).__name__}: {exc}",
                evidence={
                    "sample_start": sample_start.isoformat(),
                    "sample_end": sample_end.isoformat(),
                },
            ),
            {},
            None,
        )
    frame = pl.read_parquet(result.output_path)
    summary = result.summary
    conflicts = int(summary["conflict_counts"]["corporate_action_resolution"]) + int(
        summary["conflict_counts"]["universe_membership"]
    )
    duplicates = (
        frame.is_empty()
        or frame.select(pl.struct(["date", "isin", "series"]).is_duplicated().any()).item()
    )
    passed = (
        frame.height > 0
        and not duplicates
        and bool(summary["one_row_per_date_isin_series"])
        and bool(summary["adjustment_evidence"]["valid"])
        and conflicts == 0
        and int(summary["point_in_time_universe"]["membership_status_counts"].get("conflict", 0))
        == 0
    )
    return (
        GateCheck(
            name="research_input_rebuild",
            passed=passed,
            detail=(
                f"{frame.height} rows, {summary['unique_securities']} securities, "
                f"{len(summary['decision_dates'])} decisions, {conflicts} conflicts"
            ),
            evidence={
                "rows": frame.height,
                "unique_securities": summary["unique_securities"],
                "decision_dates": summary["decision_dates"],
                "required_partition_dates": summary["required_partition_dates"],
                "one_row_per_date_isin_series": summary["one_row_per_date_isin_series"],
                "adjustment_valid": summary["adjustment_evidence"]["valid"],
                "conflicts": conflicts,
                "membership_status_counts": summary["point_in_time_universe"][
                    "membership_status_counts"
                ],
                "output_sha256": summary["output_sha256"],
            },
        ),
        summary,
        frame,
    )


def _repeatability_check(
    status_path: Path,
    actions_path: Path,
    resolutions_path: Path,
    data_dir: Path,
    output_dir: Path,
    sample_start: date,
    sample_end: date,
) -> GateCheck:
    hashes = []
    for name in ("repeat_a", "repeat_b"):
        target = output_dir / name
        try:
            result = build_eq_research_inputs(
                status_path,
                actions_path,
                resolutions_path,
                data_dir,
                target,
                sample_start,
                sample_end,
                overwrite=False,
            )
        except Exception as exc:  # noqa: BLE001
            return GateCheck(
                name="research_input_repeatability",
                passed=False,
                detail=f"{name}: {type(exc).__name__}: {exc}",
                evidence={},
            )
        hashes.append(_sha256(result.output_path))
    passed = len(set(hashes)) == 1
    return GateCheck(
        name="research_input_repeatability",
        passed=passed,
        detail=f"hashes_equal={passed}; hash={hashes[0]}",
        evidence={"output_hashes": hashes},
    )


def _action_boundary_check(
    frame: pl.DataFrame | None,
    summary: dict[str, object],
    symbol: str = "KMEW",
) -> GateCheck:
    if frame is None or frame.is_empty():
        return GateCheck(
            name="corporate_action_boundary",
            passed=False,
            detail="No research panel available for action-boundary check",
            evidence={},
        )
    symbol_rows = frame.filter(pl.col("symbol") == symbol).sort("date")
    if symbol_rows.is_empty():
        return GateCheck(
            name="corporate_action_boundary",
            passed=False,
            detail=f"No {symbol} rows in the sample research panel",
            evidence={"symbol": symbol},
        )
    applied = symbol_rows.filter(pl.col("applied_action_ids") != "")
    if applied.is_empty():
        return GateCheck(
            name="corporate_action_boundary",
            passed=False,
            detail=f"No applied split/bonus event found for {symbol} in sample",
            evidence={
                "symbol": symbol,
                "dates": symbol_rows["date"].to_list(),
                "resolved_action_ids": summary.get("resolved_split_bonus_action_ids"),
            },
        )
    factor_before = applied["adjustment_factor"].to_list()
    dates = applied["date"].cast(pl.String).to_list()
    adjustment_evidence = summary.get("adjustment_evidence", {})
    valid_adjustment = bool(adjustment_evidence.get("valid", False))
    passed = all(value < 1.0 for value in factor_before) and valid_adjustment
    return GateCheck(
        name="corporate_action_boundary",
        passed=passed,
        detail=(
            f"{symbol}: {len(applied)} pre-event adjustment row(s), "
            f"max recomputation error "
            f"{adjustment_evidence.get('max_absolute_recomputation_error')}"
        ),
        evidence={
            "symbol": symbol,
            "dates": dates,
            "factors": factor_before,
            "event_ids": applied["applied_action_ids"].to_list(),
            "adjustment_evidence": adjustment_evidence,
        },
    )


def _comparison_check(
    actions_path: Path,
    resolutions_path: Path,
    data_dir: Path,
    output_dir: Path,
) -> GateCheck:
    try:
        summary = run_corporate_action_adjustment_comparison(
            actions_path,
            resolutions_path,
            data_dir,
            output_dir,
            "tejhq",
            "nse_cm_all_series",
        )
    except Exception as exc:  # noqa: BLE001
        return GateCheck(
            name="provider_adjustment_regression",
            passed=False,
            detail=f"{type(exc).__name__}: {exc}",
            evidence={},
        )
    transitions = summary.get("status_transitions", {})
    regressed = sum(
        count
        for transition, count in transitions.items()
        if transition.startswith("ready_for_review -> ")
        and not transition.endswith("ready_for_review")
    )
    baseline_ready = int(summary["baseline_audit_status_counts"].get("ready_for_review", 0))
    candidate_ready = int(summary["candidate_audit_status_counts"].get("ready_for_review", 0))
    passed = regressed == 0 and candidate_ready >= baseline_ready
    return GateCheck(
        name="provider_adjustment_regression",
        passed=passed,
        detail=(
            f"{summary['total_compared_events']} events, "
            f"baseline={baseline_ready}, candidate={candidate_ready}, "
            f"regressed={regressed}"
        ),
        evidence={
            "total_compared_events": summary["total_compared_events"],
            "baseline_ready": baseline_ready,
            "candidate_ready": candidate_ready,
            "regressed_ready_events": regressed,
            "status_transitions": transitions,
            "newly_ready_for_review": summary["newly_ready_for_review"],
        },
    )


def _verdict(checks: list[GateCheck]) -> str:
    if any(not check.passed for check in checks):
        return VERDICT_FAIL
    if any(check.warning for check in checks):
        return VERDICT_WARNINGS
    return VERDICT_PASS


def run_research_integrity_gate(
    data_dir: Path = Path("data/raw"),
    archive_dir: Path = Path("data/source/nse_cm_bhavcopy"),
    status_path: Path = Path("data/reference/nse_mii_security_status_observations.csv"),
    actions_path: Path = Path("data/reference/corporate_actions.csv"),
    resolutions_path: Path = Path("data/corporate_action_identity_audit/resolutions.csv"),
    output_dir: Path = Path("data/research_integrity"),
    sample_start: date = date(2025, 12, 18),
    sample_end: date = date(2025, 12, 22),
    *,
    work_dir: Path | None = None,
) -> dict[str, object]:
    """Run fail-closed tests, provenance audits, and real-data rebuild checks."""
    output_dir.mkdir(parents=True, exist_ok=True)
    required_inputs = {
        "status_observations": status_path,
        "corporate_actions": actions_path,
        "identity_resolutions": resolutions_path,
    }
    missing_inputs = [str(path) for path in required_inputs.values() if not path.is_file()]
    pytest_command = [sys.executable, "-m", "pytest", "-q"]
    pytest_options = {}
    if work_dir is not None:
        pytest_command += ["--basetemp", str((work_dir / "pytest").resolve())]
        pytest_options["env"] = {**os.environ, "TMPDIR": str(work_dir.resolve())}
    checks = [
        _command_check("ruff", ["ruff", "check", "."]),
        _command_check("pytest", pytest_command, timeout=900, **pytest_options),
        GateCheck(
            name="required_inputs",
            passed=not missing_inputs,
            detail=(
                "All required reference inputs are present"
                if not missing_inputs
                else f"Missing {len(missing_inputs)} required input(s)"
            ),
            evidence={"missing_paths": missing_inputs},
        ),
    ]
    quality_summary: dict[str, object] = {}
    with tempfile.TemporaryDirectory(prefix="research-integrity-", dir=work_dir) as scratch:
        temp_root = Path(scratch)
        quality_check, quality_summary = _quality_check(
            data_dir, archive_dir, temp_root / "nse_cm_quality"
        )
        checks.append(quality_check)
        if missing_inputs:
            detail = "Skipped because required reference inputs are missing"
            checks.extend(
                [
                    GateCheck("research_input_rebuild", False, detail, {}),
                    GateCheck("research_input_repeatability", False, detail, {}),
                    GateCheck("corporate_action_boundary", False, detail, {}),
                    GateCheck("provider_adjustment_regression", False, detail, {}),
                ]
            )
        else:
            rebuild_check, rebuild_summary, frame = _research_input_check(
                status_path,
                actions_path,
                resolutions_path,
                data_dir,
                temp_root / "research_inputs",
                sample_start,
                sample_end,
            )
            checks.append(rebuild_check)
            checks.append(
                _repeatability_check(
                    status_path,
                    actions_path,
                    resolutions_path,
                    data_dir,
                    temp_root / "repeatability",
                    sample_start,
                    sample_end,
                )
            )
            checks.append(_action_boundary_check(frame, rebuild_summary))
            checks.append(
                _comparison_check(
                    actions_path,
                    resolutions_path,
                    data_dir,
                    temp_root / "provider_comparison",
                )
            )
    verdict = _verdict(checks)
    result = {
        "schema_version": 1,
        "verdict": verdict,
        "passed": verdict != VERDICT_FAIL,
        "failed_checks": [check.name for check in checks if not check.passed],
        "warning_checks": [check.name for check in checks if check.warning],
        "checks": [
            {
                "name": check.name,
                "passed": check.passed,
                "warning": check.warning,
                "detail": check.detail,
                "evidence": check.evidence,
            }
            for check in checks
        ],
        "sample_start": sample_start.isoformat(),
        "sample_end": sample_end.isoformat(),
        "input_hashes": {
            name: _sha256(path) if path.is_file() else None
            for name, path in required_inputs.items()
        },
        "quality_summary": {
            "rows": quality_summary.get("rows"),
            "parquet_files_read": quality_summary.get("parquet_files_read"),
            "integrity_issue_count": quality_summary.get("integrity_issue_count"),
            "exact_date_identity_conflicts": quality_summary.get(
                "exact_date_symbol_series_isin_conflicts"
            ),
            "warning_rows": quality_summary.get("rows_with_warnings"),
        },
    }
    report_path = output_dir / "summary.json"
    temporary = output_dir / "summary.json.tmp"
    temporary.write_text(
        json.dumps(result, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, report_path)
    return result
