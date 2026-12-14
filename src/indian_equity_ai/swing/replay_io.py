"""Atomic publication for deterministic paired-book replay fixtures."""

import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from indian_equity_ai.swing.contracts import ReplayResult
from indian_equity_ai.swing.report import render_replay_report
from indian_equity_ai.swing.runner import ReplayError, assert_hash_chain


def write_replay_result(
    result: ReplayResult,
    fixture_path: Path,
    output_dir: Path,
    *,
    fail_before_publish: bool = False,
) -> Path:
    """Stage all outputs, reject existing destinations, then atomically publish."""
    assert_hash_chain(result)
    if output_dir.exists():
        raise ReplayError(f"Output directory already exists: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=output_dir.parent))
    try:
        report = render_replay_report(result)
        (staging / "replay.json").write_text(
            result.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        (staging / "report.md").write_text(report, encoding="utf-8")
        if fail_before_publish:
            raise ReplayError("Injected crash before replay publication")
        hashes = {
            name: hashlib.sha256((staging / name).read_bytes()).hexdigest()
            for name in ("replay.json", "report.md")
        }
        (staging / "manifest.json").write_text(
            json.dumps({
                "schema_version": 1,
                "status": result.run_status,
                "protocol_id": result.protocol_id,
                "fixture_sha256": hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
                "state_hashes": result.state_hashes,
                "output_hashes": hashes,
            }, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        staging.replace(output_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return output_dir / "report.md"
