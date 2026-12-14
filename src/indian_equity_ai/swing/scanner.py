"""Deterministic EQ-only breakout scan over an approved as-of snapshot."""

import hashlib
import json
import shutil
import tempfile
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import polars as pl

from indian_equity_ai.reference.corporate_action_gap_audit import (
    read_corporate_action_resolution_csv,
)
from indian_equity_ai.reference.corporate_actions import (
    build_price_adjustment_factors,
    read_corporate_actions_csv,
)
from indian_equity_ai.swing.contracts import (
    Candidate,
    CandidateExclusion,
    Identity,
    ScanPolicy,
    ScanResult,
)
from indian_equity_ai.swing.snapshot import (
    SnapshotInputs,
    build_as_of_snapshot,
)

PAISE = Decimal(100)
SCORE_QUANTUM = Decimal("0.000000000001")


def _candidate_id(snapshot_id: str, identity: Identity) -> str:
    material = (
        f"{snapshot_id}|"
        f"{identity.exchange}|"
        f"{identity.segment}|"
        f"{identity.isin}|"
        f"{identity.series}|"
        f"{identity.exchange_instrument_id}"
    )
    return f"candidate-{hashlib.sha256(material.encode()).hexdigest()[:24]}"


def _paise(value: Decimal) -> int:
    return int((value * PAISE).to_integral_value(rounding=ROUND_HALF_UP))


def _bar_for(member: dict, frame: pl.DataFrame) -> tuple[dict | None, list[str]]:
    required = {
        "isin": member["isin"],
        "series": "EQ",
        "exchange_instrument_id": member["exchange_instrument_id"],
    }
    rows = frame
    for column, value in required.items():
        rows = rows.filter(pl.col(column) == value)
    if rows.is_empty():
        return None, ["missing_bar"]
    if rows.height != 1:
        return None, ["duplicate_exact_identity_bar"]
    row = rows.row(0, named=True)
    reasons = []
    if row["symbol"] != member["symbol_at_decision"]:
        reasons.append("identity_symbol_changed_without_scan_transition")
    if not row.get("source_row_sha256"):
        reasons.append("missing_bar_provenance")
    numeric = ("open", "high", "low", "close", "volume", "turnover")
    if any(row.get(field) is None or float(row[field]) <= 0 for field in numeric):
        reasons.append("invalid_bar_values")
    elif not row["low"] <= min(row["open"], row["close"]) <= max(
        row["open"], row["close"]
    ) <= row["high"]:
        reasons.append("invalid_ohlc_order")
    return row, reasons


def _member_actions(
    inputs: SnapshotInputs,
    member: dict,
    actions: list,
    resolutions_by_id: dict,
) -> tuple[list, list[str]]:
    relevant = []
    reasons = set()
    first_session = inputs.sessions[0]
    for action in actions:
        resolution = resolutions_by_id.get(action.event_id)
        same_identity = (
            action.isin == member["isin"]
            or (
                resolution is not None
                and resolution.isin == member["isin"]
                and member["exchange_instrument_id"]
                in resolution.exchange_instrument_ids
            )
        )
        if not same_identity or not first_session <= action.ex_date <= inputs.as_of:
            continue
        if (
            action.series != "EQ"
            or resolution is None
            or not resolution.resolution_status.startswith("resolved_")
        ):
            reasons.add("unresolved_corporate_action")
        elif action.action_type in {"split", "bonus"}:
            relevant.append(action)
        else:
            reasons.add("unsupported_corporate_action")
    return relevant, sorted(reasons)


def scan_snapshot(
    inputs: SnapshotInputs,
    policy: ScanPolicy | None = None,
) -> ScanResult:
    """Rank exact-identity breakouts and retain every membership rejection."""
    selected_policy = policy or ScanPolicy(schema_version=1)
    if selected_policy.range_sessions + 1 != len(inputs.sessions):
        raise ValueError("Snapshot and scanner range-session policies disagree")
    candidates_with_scores: list[tuple[Decimal, str, Candidate]] = []
    exclusions: list[CandidateExclusion] = []
    members = inputs.members.sort("canonical_identity")
    actions = read_corporate_actions_csv(inputs.actions_path)
    resolutions_by_id = {
        resolution.event_id: resolution
        for resolution in read_corporate_action_resolution_csv(inputs.resolutions_path)
    }
    counts: Counter[str] = Counter(membership=members.height)
    for member in members.iter_rows(named=True):
        identity_key = str(member["canonical_identity"])
        reasons = []
        if member["membership_status"] != "eligible":
            reasons.append(f"membership_{member['membership_status']}")
        if not all(member[field] for field in (
            "isin", "symbol_at_decision", "exchange_instrument_id",
        )):
            reasons.append("unknown_exact_identity")
        if reasons:
            exclusions.append(CandidateExclusion(
                canonical_identity=identity_key,
                symbol=str(member["symbol_at_decision"] or ""),
                reasons=tuple(sorted(reasons)),
            ))
            continue
        counts["eligible"] += 1
        class_key = (member["isin"], member["exchange_instrument_id"])
        if inputs.classes.get(class_key) != "ordinary_share":
            exclusions.append(CandidateExclusion(
                canonical_identity=identity_key,
                symbol=member["symbol_at_decision"],
                reasons=("not_qualified_ordinary_share",),
            ))
            continue
        counts["classified"] += 1
        bars = []
        for day in inputs.sessions:
            bar, bar_reasons = _bar_for(member, inputs.bars[day])
            reasons.extend(bar_reasons)
            if bar is not None:
                bars.append((day, bar))
        if reasons or len(bars) != selected_policy.range_sessions + 1:
            exclusions.append(CandidateExclusion(
                canonical_identity=identity_key,
                symbol=member["symbol_at_decision"],
                reasons=tuple(sorted(set(reasons) or {"incomplete_session_window"})),
            ))
            continue
        counts["complete_window"] += 1
        member_actions, action_reasons = _member_actions(
            inputs, member, actions, resolutions_by_id
        )
        if action_reasons:
            exclusions.append(CandidateExclusion(
                canonical_identity=identity_key,
                symbol=member["symbol_at_decision"],
                reasons=tuple(action_reasons),
            ))
            continue
        factors = build_price_adjustment_factors(
            [day for day, _ in bars], member_actions, as_of_date=inputs.as_of
        )
        adjusted = {
            day: {
                "open": Decimal(str(bar["open"])) * factors[day],
                "high": Decimal(str(bar["high"])) * factors[day],
                "low": Decimal(str(bar["low"])) * factors[day],
                "close": Decimal(str(bar["close"])) * factors[day],
            }
            for day, bar in bars
        }
        prior_bars = bars[:-1]
        average_turnover = sum(
            Decimal(str(bar["turnover"])) for _, bar in prior_bars
        ) / selected_policy.range_sessions
        if average_turnover < selected_policy.minimum_turnover_inr:
            exclusions.append(CandidateExclusion(
                canonical_identity=identity_key,
                symbol=member["symbol_at_decision"],
                reasons=("mean_turnover_below_threshold",),
            ))
            continue
        counts["liquid"] += 1
        prior_high = max(adjusted[day]["high"] for day in dict(prior_bars))
        close = adjusted[inputs.as_of]["close"]
        if close <= prior_high:
            exclusions.append(CandidateExclusion(
                canonical_identity=identity_key,
                symbol=member["symbol_at_decision"],
                reasons=("not_strict_breakout",),
            ))
            continue
        identity = Identity(
            exchange="NSE",
            segment="CM",
            isin=member["isin"],
            series="EQ",
            symbol=member["symbol_at_decision"],
            exchange_instrument_id=member["exchange_instrument_id"],
        )
        score = ((close / prior_high) - 1).quantize(SCORE_QUANTUM)
        candidate_id = _candidate_id(inputs.snapshot.snapshot_id, identity)
        candidate = Candidate(
            candidate_id=candidate_id,
            snapshot_id=inputs.snapshot.snapshot_id,
            identity=identity,
            prior_range_high_paise=_paise(prior_high),
            raw_reference_close_paise=_paise(Decimal(str(bars[-1][1]["close"]))),
            adjusted_close_paise=_paise(close),
            trailing_adjusted_closes_paise=tuple(
                _paise(adjusted[day]["close"]) for day in inputs.sessions
            ),
            breakout_score=score,
            trailing_turnover_inr=int(
                average_turnover.to_integral_value(rounding=ROUND_HALF_UP)
            ),
            rank=1,
            evidence_ids=tuple(
                f"bar:{bar['source_row_sha256']}" for _, bar in bars
            ),
        )
        candidates_with_scores.append((score, identity_key, candidate))
    candidates_with_scores.sort(key=lambda row: (-row[0], row[1]))
    candidates = []
    for rank, (_, _, candidate) in enumerate(
        candidates_with_scores[:selected_policy.maximum_shortlist], start=1
    ):
        candidates.append(candidate.model_copy(update={"rank": rank}))
    counts["breakout"] = len(candidates_with_scores)
    counts["shortlisted"] = len(candidates)
    return ScanResult(
        schema_version=1,
        snapshot=inputs.snapshot,
        next_session=inputs.next_session,
        policy=selected_policy,
        candidates=tuple(candidates),
        exclusions=tuple(sorted(
            exclusions, key=lambda row: (row.canonical_identity, row.reasons)
        )),
        coverage_funnel={
            "membership": counts["membership"],
            "eligible": counts["eligible"],
            "classified": counts["classified"],
            "complete_window": counts["complete_window"],
            "liquid": counts["liquid"],
            "breakout": counts["breakout"],
            "shortlisted": counts["shortlisted"],
        },
        run_status="DIAGNOSTIC_SCAN",
    )


def scan_as_of(
    as_of,
    data_dir: Path,
    status_file: Path,
    calendar_file: Path,
    evidence_file: Path | None,
    instrument_class_file: Path,
    actions_file: Path,
    resolutions_file: Path,
    *,
    mode="historical",
    require_complete_class_coverage: bool = False,
) -> ScanResult:
    """Convenience entry point for the I/O-bound scanner."""
    inputs = build_as_of_snapshot(
        as_of,
        data_dir,
        status_file,
        calendar_file,
        evidence_file,
        instrument_class_file,
        actions_file,
        resolutions_file,
        mode=mode,
        require_complete_class_coverage=require_complete_class_coverage,
    )
    return scan_snapshot(inputs)


def _candidate_row(candidate: Candidate) -> dict[str, object]:
    row = candidate.model_dump(mode="json")
    identity = row.pop("identity")
    return {
        **row,
        **identity,
        "evidence_ids": json.dumps(row["evidence_ids"]),
        "trailing_adjusted_closes_paise": json.dumps(
            row["trailing_adjusted_closes_paise"]
        ),
    }


def write_scan_result(result: ScanResult, output_dir: Path) -> Path:
    """Atomically publish one immutable scanner bundle."""
    if output_dir.exists():
        raise FileExistsError(f"Output directory already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=output_dir.parent))
    try:
        snapshot = result.snapshot.model_dump(mode="json")
        snapshot_frame = pl.DataFrame([{
            **snapshot,
            "source_hashes": json.dumps(snapshot["source_hashes"]),
            "evidence_version_hashes": json.dumps(snapshot["evidence_version_hashes"]),
            "rejection_reasons": json.dumps(snapshot["rejection_reasons"]),
        }])
        candidate_rows = [_candidate_row(candidate) for candidate in result.candidates]
        candidates_frame = (
            pl.DataFrame(candidate_rows)
            if candidate_rows else pl.DataFrame(schema={
                "candidate_id": pl.String,
                "snapshot_id": pl.String,
                "prior_range_high_paise": pl.Int64,
                "raw_reference_close_paise": pl.Int64,
                "adjusted_close_paise": pl.Int64,
                "trailing_adjusted_closes_paise": pl.String,
                "breakout_score": pl.Float64,
                "trailing_turnover_inr": pl.Int64,
                "rank": pl.Int64,
                "evidence_ids": pl.String,
                "exchange": pl.String,
                "segment": pl.String,
                "isin": pl.String,
                "series": pl.String,
                "symbol": pl.String,
                "exchange_instrument_id": pl.String,
            })
        )
        exclusions = [row.model_dump(mode="json") for row in result.exclusions]
        exclusion_frame = pl.DataFrame(exclusions, schema={
            "canonical_identity": pl.String,
            "symbol": pl.String,
            "reasons": pl.List(pl.String),
        })
        snapshot_frame.write_parquet(staging / "snapshot.parquet", compression="zstd")
        candidates_frame.write_parquet(staging / "candidates.parquet", compression="zstd")
        exclusion_frame.write_parquet(staging / "exclusions.parquet", compression="zstd")
        report_lines = [
            "# Swing As-of Scan",
            "",
            f"**Status:** `{result.run_status}`",
            f"**Decision session:** `{result.snapshot.session}`",
            f"**Next session:** `{result.next_session}`",
            f"**Snapshot:** `{result.snapshot.snapshot_id}`",
            "",
            "| Stage | Count |",
            "| --- | ---: |",
        ]
        report_lines.extend(
            f"| {name} | {count} |" for name, count in result.coverage_funnel.items()
        )
        report_lines.extend(["", "## Shortlist", ""])
        if result.candidates:
            report_lines.extend([
                "| Rank | Symbol | Score | Prior high (INR) | Close (INR) |",
                "| ---: | --- | ---: | ---: | ---: |",
            ])
            for candidate in result.candidates:
                report_lines.append(
                    f"| {candidate.rank} | {candidate.identity.symbol} | "
                    f"{candidate.breakout_score} | "
                    f"{candidate.prior_range_high_paise / 100:.2f} | "
                    f"{candidate.raw_reference_close_paise / 100:.2f} |"
                )
        else:
            report_lines.append("No breakout candidates qualified.")
        if result.snapshot.rejection_reasons:
            report_lines.extend(["", "## Historical-source assumptions", ""])
            report_lines.extend(
                f"- `{reason}`" for reason in result.snapshot.rejection_reasons
            )
        report_lines.extend([
            "",
            "> Diagnostic only. A qualified scan does not establish fills, returns, or edge.",
            "",
        ])
        report = "\n".join(report_lines)
        (staging / "report.md").write_text(report, encoding="utf-8")
        output_hashes = {
            name: hashlib.sha256((staging / name).read_bytes()).hexdigest()
            for name in ("snapshot.parquet", "candidates.parquet", "exclusions.parquet",
                         "report.md")
        }
        manifest = {
            "schema_version": 1,
            "status": result.run_status,
            "snapshot_id": result.snapshot.snapshot_id,
            "source_hashes": list(result.snapshot.source_hashes),
            "evidence_version_hashes": result.snapshot.evidence_version_hashes,
            "historical_source_assumptions": list(result.snapshot.rejection_reasons),
            "output_hashes": output_hashes,
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        staging.replace(output_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return output_dir / "report.md"
