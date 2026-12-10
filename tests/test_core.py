"""
Tests for local_storage_squared/core.py (A8 — run_backup + device_info).

run_backup runs spec run-flow steps 1-8 (M1: skip-by-key only). It verifies
every destination file's hash against the source, emits events, and returns a
Report matching the contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from blake3 import blake3

from local_storage_squared import core, events
from local_storage_squared.drive import BackupRoot
from local_storage_squared.sources.base import (
    DeviceLocked,
    DeviceUntrusted,
)
from local_storage_squared.sources.fake import FakeSource, make_library


def _hydrate(src: FakeSource, lib) -> None:
    for lf in lib:
        src.add_file(lf.path, lf._content, mtime=lf.mtime)


def _make_factory(lib):
    def factory() -> FakeSource:
        s = FakeSource()
        _hydrate(s, lib)
        return s

    return factory


def _all_dest_files(root: BackupRoot) -> list[Path]:
    device_dirs = [
        p
        for p in root.backup_dir.iterdir()
        if p.is_dir() and p.name != root.meta_dir.name
    ]
    files: list[Path] = []
    for d in device_dirs:
        files.extend(p for p in d.rglob("*") if p.is_file())
    return files


def test_end_to_end_every_dest_hash_matches_source(tmp_path):
    lib = make_library(30, seed=1)
    factory = _make_factory(lib)
    opts = core.Options(drive=str(tmp_path), workers=2)

    report = core.run_backup(factory, str(tmp_path), opts, events=None)

    assert report.outcome == "completed"
    assert report.failed == 0
    # Build the set of source hashes.
    src_hashes = set()
    for lf in lib:
        src_hashes.add(blake3(lf._content).hexdigest())

    dest_files = _all_dest_files(BackupRoot(tmp_path))
    assert dest_files, "expected destination files to be written"
    for df in dest_files:
        h = blake3(df.read_bytes()).hexdigest()
        assert h in src_hashes, f"{df} hash not found among source hashes"

    # copied + duplicates accounts for the whole library (no skips first run).
    assert report.copied + report.duplicates == len(lib)
    assert report.skipped == 0


def test_rerun_skips_by_key(tmp_path):
    lib = make_library(20, seed=2)
    factory = _make_factory(lib)
    opts = core.Options(drive=str(tmp_path), workers=2)

    first = core.run_backup(factory, str(tmp_path), opts, events=None)
    assert first.copied + first.duplicates == len(lib)

    second = core.run_backup(factory, str(tmp_path), opts, events=None)
    assert second.copied == 0
    assert second.duplicates == 0
    assert second.skipped == len(lib)


def test_emits_progress_and_finished_and_state_events(tmp_path):
    lib = make_library(10, seed=3)
    factory = _make_factory(lib)
    opts = core.Options(drive=str(tmp_path), workers=1)

    seen: list[object] = []
    core.run_backup(factory, str(tmp_path), opts, events=seen.append)

    kinds = {type(e).__name__ for e in seen}
    assert "Progress" in kinds
    assert "Finished" in kinds
    assert "StateChanged" in kinds


def test_device_info_counts_and_bytes(tmp_path):
    lib = make_library(12, seed=4)
    factory = _make_factory(lib)
    info = core.device_info(factory)
    assert info["name"] == "Fake iPhone"
    assert info["item_count"] == len(lib)
    assert info["total_bytes"] == sum(lf.size for lf in lib)
    assert info["id"]


def test_device_info_propagates_locked_error():
    class LockedSource(FakeSource):
        def list_files(self):
            raise DeviceLocked("locked")

        def device_name(self):
            raise DeviceLocked("locked")

    with pytest.raises(DeviceLocked):
        core.device_info(lambda: LockedSource())


def test_device_info_propagates_untrusted_error():
    class UntrustedSource(FakeSource):
        def device_name(self):
            raise DeviceUntrusted("trust")

    with pytest.raises(DeviceUntrusted):
        core.device_info(lambda: UntrustedSource())
