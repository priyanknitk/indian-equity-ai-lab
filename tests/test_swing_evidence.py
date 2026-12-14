import hashlib
import json
from datetime import date, datetime

import polars as pl
import pytest
from typer.testing import CliRunner

from indian_equity_ai.cli import app
from indian_equity_ai.reference.swing_preflight import audit_swing_evidence
from indian_equity_ai.reference.swing_versions import audit_versions, load_evidence_versions

T = date(2025, 1, 31)
NEXT = date(2025, 2, 1)
CUTOFF = datetime.fromisoformat("2025-01-31T20:00:00+05:30")


def _version(root, name, *, receipt=None, capture=None, supersedes=None, **overrides):
    path = root / name
    payload = name.encode()
    path.write_bytes(payload)
    return {
        "kind": "mii", "session": T.isoformat(), "source": "fixture:nse",
        "artifact": name, "sha256": hashlib.sha256(payload).hexdigest(),
        "publication": {"at": receipt, "ref": "fixture:release"} if receipt else None,
        "capture": {"at": capture, "ref": "fixture:capture"} if capture else None,
        "supersedes": supersedes, **overrides,
    }


def _manifest(root, *versions):
    path = root / "versions.json"
    path.write_text(json.dumps({"schema_version": 1, "versions": versions}))
    return path


def test_version_boundary_and_late_revision_do_not_rewrite_history(tmp_path):
    timely = _version(tmp_path, "v1", receipt=CUTOFF.isoformat())
    late = _version(
        tmp_path, "v2", receipt="2025-01-31T20:01+05:30", supersedes=timely["sha256"],
    )
    unknown = _version(tmp_path, "no-proof")
    _, groups = load_evidence_versions(_manifest(tmp_path, late, timely, unknown))
    versions = groups["mii", T]

    historical = audit_versions(versions, CUTOFF, "historical")
    assert historical["selected_sha256"] == timely["sha256"]
    assert {row["availability"] for row in historical["versions"]} == {
        "timely_attested", "late", "no_timing_receipt",
    }
    assert audit_versions(versions, CUTOFF, "prospective")["status"] == "no_timely_version"
    conflict = _version(tmp_path, "other", capture=CUTOFF.isoformat())
    _, groups = load_evidence_versions(_manifest(tmp_path, timely, conflict))
    assert audit_versions(groups["mii", T], CUTOFF, "historical")["status"] == "conflict"
    assert (
        audit_versions(groups["mii", T], CUTOFF, "prospective")["selected_sha256"]
        == conflict["sha256"]
    )


def test_manifest_rejects_tampered_bytes_and_naive_receipt(tmp_path):
    version = _version(tmp_path, "payload", receipt="2025-01-31T14:30:00")
    with pytest.raises(ValueError, match="timezone"):
        load_evidence_versions(_manifest(tmp_path, version))
    version["publication"]["at"] = "1738333800"
    with pytest.raises(ValueError, match="Invalid isoformat"):
        load_evidence_versions(_manifest(tmp_path, version))
    version["publication"]["at"] = 1738333800
    with pytest.raises(ValueError, match="ISO timestamp"):
        load_evidence_versions(_manifest(tmp_path, version))
    version["publication"]["at"] = CUTOFF.isoformat()
    (tmp_path / "payload").write_text("changed")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_evidence_versions(_manifest(tmp_path, version))


def _status(root):
    path = root / "status.csv"
    path.write_text(
        "observation_date,exchange,segment,symbol,series,isin,exchange_instrument_id,"
        "instrument_name,normal_market_status,normal_market_eligibility,deletion_flag,"
        "source,source_url\n"
        "2025-01-31,NSE,CM,ABC,EQ,INE1,1001,ABC,6,1,N,MII,fixture:mii\n"
        "2025-01-31,NSE,CM,DEF,EQ,INE2,1002,DEF,6,1,N,MII,fixture:mii\n"
        "2025-01-31,NSE,CM,XYZ,SM,INE3,1003,XYZ,6,1,N,MII,fixture:mii\n"
    )
    return path


def _partition(root, day, *, series="EQ", provider="nse_cm_all_series"):
    path = root / f"provider={provider}" / "interval=1d" / "year=2025" / f"date={day}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "date": [day], "series": [series], "isin": ["INE1"], "symbol": ["ABC"],
        "exchange_instrument_id": ["1001"], "open": [100.0], "high": [101.0],
        "low": [99.0], "close": [100.0], "volume": [100], "turnover": [10000.0],
    }).write_parquet(path)


def _calendar(root):
    path = root / "calendar.csv"
    path.write_text(
        "date,kind,open_at,close_at,cutoff_at,source_ref\n"
        "2025-01-31,regular,2025-01-31T09:15+05:30,2025-01-31T15:30+05:30,"
        "2025-01-31T20:00+05:30,fixture:regular\n"
        "2025-02-01,special,2025-02-01T09:15+05:30,2025-02-01T15:30+05:30,"
        "2025-02-01T20:00+05:30,fixture:special\n"
    )
    return path


def test_audit_separates_membership_bars_and_next_open(tmp_path):
    _partition(tmp_path, T)
    _partition(tmp_path, NEXT, series="BE")
    _partition(tmp_path, NEXT, provider="tejhq")
    calendar = _calendar(tmp_path)
    status = _status(tmp_path)
    after_open = _version(
        tmp_path, "late-restrictions", kind="opening_restrictions",
        session=NEXT.isoformat(), receipt="2025-02-01T15:31+05:30",
    )
    evidence = _manifest(tmp_path, after_open)
    result = audit_swing_evidence(
        tmp_path, status, T, NEXT, calendar_file=calendar, evidence_file=evidence,
    )
    first, next_day = result["coverage"]
    assert first["eligible_members"] == 2
    assert first["eligible_market_status_counts"] == {"observed_bar": 1, "absent_bar": 1}
    assert next_day["eligible_members"] is None
    assert result["opening_rows"][0]["market_status"] == "absent_bar"
    assert first["opening_versions"]["opening_restrictions"]["versions"][0]["availability"] == "late"
    assert not any(row["decision_usable"] for row in result["decision_rows"])
    assert not any(row["open_usable"] for row in result["opening_rows"])
    assert result["verdict"] == "BLOCKED_NO_ESTIMATE"


def test_missing_partition_still_counts_eligible_members_and_cli_replays(tmp_path):
    runner = CliRunner()
    args = [
        "audit-swing-evidence", "--start", T.isoformat(), "--end", NEXT.isoformat(),
        "--data-dir", str(tmp_path), "--calendar-file", str(_calendar(tmp_path)),
        "--status-observations", str(_status(tmp_path)),
    ]
    reports = [tmp_path / name for name in ("one.json", "two.json")]
    for output in reports:
        run = runner.invoke(app, [*args, "--output-file", str(output)])
        assert run.exit_code == 1, run.output
    assert reports[0].read_bytes() == reports[1].read_bytes()
    report = json.loads(reports[0].read_bytes())
    assert report["coverage"][0]["eligible_market_status_counts"] == {"missing_partition": 2}
    assert report["opening_rows"][0]["market_status"] == "missing_partition"
    assert "instrument_class_sha256" not in report["inputs"]
    assert all(row["classification_status"] == "unverified" for row in report["decision_rows"])


def test_audit_optional_instrument_class_file_populates_statuses(tmp_path):
    _partition(tmp_path, T)
    classes = tmp_path / "classes.csv"
    classes.write_text(
        "observation_date,exchange,segment,isin,series,exchange_instrument_id,instrument_class\n"
        "2025-01-31,NSE,CM,INE1,EQ,1001,ordinary_share\n"
        "2025-01-31,NSE,CM,INE2,EQ,1002,etf\n",
        encoding="utf-8",
    )
    result = audit_swing_evidence(
        tmp_path,
        _status(tmp_path),
        T,
        NEXT,
        calendar_file=_calendar(tmp_path),
        instrument_class_file=classes,
    )
    assert result["inputs"]["instrument_class_sha256"] == hashlib.sha256(
        classes.read_bytes()
    ).hexdigest()
    by_isin = {row["isin"]: row["classification_status"] for row in result["decision_rows"]}
    assert by_isin == {"INE1": "ordinary_share", "INE2": "non_ordinary:etf"}
    assert result["verdict"] == "BLOCKED_NO_ESTIMATE"
