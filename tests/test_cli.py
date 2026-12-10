"""
Tests for local_storage_squared/cli.py (A8).

The CLI is driven via subprocess with the hidden --fake flag and a tmp_path
drive dir (never a real drive letter). --fake maps the source to a
make_library FakeSource so tests and demos need no phone.

Feature 1: `device` prints name, item count and total size, with an elapsed
seconds line; a locked/untrusted phone prints a message that names the fix.
Feature 8: `backup` prints copied, skipped, failed, bytes, duration.
"""

from __future__ import annotations

import subprocess
import sys


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "local_storage_squared.cli", *args],
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_help_exits_zero():
    cp = _run(["--help"])
    assert cp.returncode == 0
    assert "backup" in cp.stdout


def test_backup_fake_prints_feature8_summary(tmp_path):
    cp = _run(["backup", "--drive", str(tmp_path), "--fake"])
    assert cp.returncode == 0, cp.stderr
    out = cp.stdout.lower()
    for token in ("copied", "skipped", "failed", "bytes", "duration"):
        assert token in out


def test_backup_fake_then_rerun_skips(tmp_path):
    first = _run(["backup", "--drive", str(tmp_path), "--fake"])
    assert first.returncode == 0, first.stderr
    second = _run(["backup", "--drive", str(tmp_path), "--fake"])
    assert second.returncode == 0, second.stderr
    # The second run copies nothing new; everything is skipped by key.
    import re

    out = second.stdout.lower()
    assert re.search(r"copied:\s+0\b", out)
    assert re.search(r"skipped:\s+60\b", out)


def test_device_fake_prints_name_count_size_and_elapsed():
    cp = _run(["device", "--fake"])
    assert cp.returncode == 0, cp.stderr
    out = cp.stdout.lower()
    assert "fake iphone" in out
    assert "item" in out  # item count label
    assert "elapsed" in out  # feature 1 timer


def test_device_locked_prints_fix():
    # Drive the locked path through the CLI's fake hook env var.
    cp = subprocess.run(
        [sys.executable, "-m", "local_storage_squared.cli", "device", "--fake"],
        capture_output=True,
        text=True,
        timeout=60,
        env={**_env(), "LSS_FAKE_DEVICE_STATE": "locked"},
    )
    assert cp.returncode != 0
    out = (cp.stdout + cp.stderr).lower()
    assert "unlock" in out


def test_device_untrusted_prints_fix():
    cp = subprocess.run(
        [sys.executable, "-m", "local_storage_squared.cli", "device", "--fake"],
        capture_output=True,
        text=True,
        timeout=60,
        env={**_env(), "LSS_FAKE_DEVICE_STATE": "untrusted"},
    )
    assert cp.returncode != 0
    out = (cp.stdout + cp.stderr).lower()
    assert "trust" in out


def test_status_fake_reports_last_run(tmp_path):
    _run(["backup", "--drive", str(tmp_path), "--fake"])
    cp = _run(["status", "--drive", str(tmp_path)])
    assert cp.returncode == 0, cp.stderr
    assert "copied" in cp.stdout.lower()


def _env() -> dict:
    import os

    return dict(os.environ)
