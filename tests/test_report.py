"""
Tests for local_storage_squared/report.py (A8).

The Report object must match docs/api-contract.md's report shape exactly; the
printed summary covers feature 8 (copied, skipped, failed, bytes, duration);
the log file is written under the BackupRoot logs dir as YYYY-MM-DD_HHMM.log.
"""

from __future__ import annotations

from local_storage_squared.drive import BackupRoot
from local_storage_squared.report import Report


def _report() -> Report:
    return Report(
        run_id=17,
        outcome="completed",
        started_at="2026-12-07T03:14:00+00:00",
        ended_at="2026-12-07T03:15:01+00:00",
        duration_seconds=61.4,
        copied=411,
        skipped=9856,
        duplicates=3,
        failed=1,
        bytes=1829000000,
        failed_files=[{"path": "/DCIM/x", "reason": "hash mismatch after 3 retries"}],
        stop_reason=None,
        remaining_count=0,
        remaining_bytes=0,
        warnings=[],
        log_path="E:\\PhoneBackup\\.local-storage-squared\\logs\\x.log",
        source="afc",
    )


def test_report_to_dict_matches_contract_keys():
    d = _report().to_dict()
    assert set(d.keys()) == {
        "run_id",
        "outcome",
        "started_at",
        "ended_at",
        "duration_seconds",
        "copied",
        "skipped",
        "duplicates",
        "failed",
        "bytes",
        "failed_files",
        "stop_reason",
        "remaining_count",
        "remaining_bytes",
        "warnings",
        "log_path",
        "source",
    }
    assert d["failed_files"][0] == {
        "path": "/DCIM/x",
        "reason": "hash mismatch after 3 retries",
    }


def test_summary_mentions_feature8_fields():
    text = _report().summary()
    for token in ("copied", "skipped", "failed", "bytes", "duration"):
        assert token.lower() in text.lower()
    assert "411" in text
    assert "9856" in text


def test_write_log_creates_dated_file_under_logs(tmp_path):
    root = BackupRoot(tmp_path)
    root.ensure()
    rep = _report()
    path = rep.write_log(root)
    assert path.exists()
    assert path.parent == root.logs_dir
    # YYYY-MM-DD_HHMM.log
    stem = path.stem
    assert len(stem) == len("2026-12-07_0315")
    assert path.suffix == ".log"
    body = path.read_text(encoding="utf-8")
    assert "copied" in body.lower()
