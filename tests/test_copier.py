"""
Tests for local_storage_squared/copier.py (A6 — Copier).

Feature 5 acceptance (spec run-flow step 7 + decisions 1-3):

  test_happy_path_hash_matches
      A clean copy: the dest file exists, its BLAKE3 matches the source, the
      manifest row is 'ok', staging is empty.

  test_corrupt_write_retried_then_succeeds
      FakeSource corrupts the file on read attempt 1; the re-read verify
      catches it, the copier retries, attempt 2 is clean -> 'ok'.

  test_persistent_corruption_fails_after_three_attempts
      FakeSource corrupts every attempt; after 3 tries the row is 'failed'
      with reason 'verify' and no dest file is left behind.

  test_short_read_marked_failed
      FakeSource returns half the bytes; byte-count check -> ShortRead ->
      'failed' with reason 'short_read', counted as a failure.

  test_never_overwrites_existing_different_content
      A pre-existing file with different content already occupies the target
      name; the copier writes a `_2` variant and never clobbers it.

Decision 1 (re-read tests the drive):

  test_reread_verify_fallback_path
      When unbuffered re-read is unavailable, the buffered fallback still
      re-reads and verifies (monkeypatched to force the fallback branch).

Dedup / adopt (decisions 2):

  test_duplicate_content_records_row_without_second_copy
      Second file with identical content -> 'duplicate', no second dest file.

  test_adopts_existing_same_hash_file
      An existing file at the target name has the SAME hash -> adopted, no `_2`.

LSS_FAULT hook:

  test_fault_hook_fires_registered_callback
      With LSS_FAULT set and a registered handler, the hook calls it at the
      named point.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from blake3 import blake3

from local_storage_squared import copier
from local_storage_squared.drive import BackupRoot
from local_storage_squared.events import FileCopied, FileFailed
from local_storage_squared.manifest import Manifest
from local_storage_squared.sources.base import SourceFile
from local_storage_squared.sources.fake import FakeSource


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _blake3_hex(data: bytes) -> str:
    return blake3(data).hexdigest()


def _setup(tmp_path: Path) -> tuple[BackupRoot, Manifest]:
    root = BackupRoot(tmp_path / "drive")
    root.ensure()
    manifest = Manifest.create(root.manifest_path)
    return root, manifest


def _source_file(src: FakeSource, path: str) -> SourceFile:
    for sf in src.list_files():
        if sf.path == path:
            return sf
    raise AssertionError(f"{path} not in source")


def _copy(
    src: FakeSource,
    root: BackupRoot,
    manifest: Manifest,
    path: str,
    *,
    events=None,
) -> copier.CopyResult:
    sf = _source_file(src, path)
    folder = manifest.get_device_folder(src.device_id(), src.device_name())
    return copier.copy_one(
        source=src,
        source_file=sf,
        manifest=manifest,
        backup_root=root,
        device_folder=folder,
        commit_lock=threading.Lock(),
        events=events,
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_happy_path_hash_matches(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    content = b"hello world" * 1000
    src.add_file("/DCIM/100APPLE/IMG_0001.JPG", content, mtime=1_700_000_000.0)

    events: list[object] = []
    result = _copy(src, root, manifest, "/DCIM/100APPLE/IMG_0001.JPG", events=events.append)

    assert result.status == "ok"
    assert result.outcome == "copied"
    dest = root.backup_dir / result.dest_path
    assert dest.is_file()
    assert _blake3_hex(dest.read_bytes()) == _blake3_hex(content)
    # Manifest row is ok.
    row = manifest.lookup_key(src.device_id(), "/DCIM/100APPLE/IMG_0001.JPG", len(content), 1_700_000_000)
    assert row is not None and row["status"] == "ok"
    assert row["content_hash"] == _blake3_hex(content)
    # Staging emptied.
    assert list(root.staging_dir.iterdir()) == []
    # Event emitted.
    assert any(isinstance(e, FileCopied) and e.outcome == "copied" for e in events)


# ---------------------------------------------------------------------------
# Corrupt write -> retried -> succeeds
# ---------------------------------------------------------------------------


def test_corrupt_write_retried_then_succeeds(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    content = b"abcdefgh" * 512
    path = "/DCIM/100APPLE/IMG_0002.JPG"
    src.add_file(path, content)
    # Corrupt the first read attempt only.
    src.configure(corrupt_on_attempt={path: 1})

    result = _copy(src, root, manifest, path)

    assert result.status == "ok"
    assert result.attempts >= 2
    dest = root.backup_dir / result.dest_path
    assert _blake3_hex(dest.read_bytes()) == _blake3_hex(content)
    assert list(root.staging_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# Persistent corruption -> failed after 3
# ---------------------------------------------------------------------------


def test_persistent_corruption_fails_after_three_attempts(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    content = b"corruptme" * 300
    path = "/DCIM/100APPLE/IMG_0003.JPG"
    src.add_file(path, content)
    events: list[object] = []

    # Model a *flaky* source whose reads never agree: every open() corrupts a
    # different byte, so the write-pass hash and the independent verify re-read
    # hash always differ. The copier must retry MAX_ATTEMPTS times and then
    # record a 'failed' row (never a success with bad bytes).
    import io

    orig_open = src.open
    counter = {"n": 0}

    def flaky_open(p: str):
        stream = orig_open(p)
        data = bytearray(stream.read())
        counter["n"] += 1
        if data:
            idx = counter["n"] % len(data)
            data[idx] ^= 0xFF  # flip a different byte each read
        return io.BytesIO(bytes(data))

    src.open = flaky_open  # type: ignore[assignment]

    result = _copy(src, root, manifest, path, events=events.append)

    assert result.status == "failed"
    assert result.reason == "verify"
    assert result.attempts == 3
    # No dest file written.
    row = manifest.lookup_key(src.device_id(), path, len(content), 1_700_000_000)
    assert row is not None and row["status"] == "failed"
    assert row["dest_path"] is None
    assert list(root.staging_dir.iterdir()) == []
    assert any(isinstance(e, FileFailed) and e.reason == "verify" for e in events)


# ---------------------------------------------------------------------------
# Short read -> failed, counted
# ---------------------------------------------------------------------------


def test_short_read_marked_failed(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    content = b"x" * 2048
    path = "/DCIM/100APPLE/IMG_0004.JPG"
    src.add_file(path, content)
    src.configure(short_read_paths={path})

    events: list[object] = []
    result = _copy(src, root, manifest, path, events=events.append)

    assert result.status == "failed"
    assert result.reason == "short_read"
    row = manifest.lookup_key(src.device_id(), path, len(content), 1_700_000_000)
    assert row is not None and row["status"] == "failed"
    assert list(root.staging_dir.iterdir()) == []
    assert any(isinstance(e, FileFailed) and e.reason == "short_read" for e in events)


# ---------------------------------------------------------------------------
# Never overwrite
# ---------------------------------------------------------------------------


def test_never_overwrites_existing_different_content(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    content = b"new-content" * 100
    path = "/DCIM/100APPLE/IMG_0005.JPG"
    src.add_file(path, content, mtime=1_700_000_000.0)

    # Pre-create a different-content file at the exact target name.
    sf = _source_file(src, path)
    folder = manifest.get_device_folder(src.device_id(), src.device_name())
    target_rel = copier._planned_dest_path(root, folder, sf, "mtime")
    pre = root.backup_dir / target_rel
    pre.parent.mkdir(parents=True, exist_ok=True)
    pre.write_bytes(b"PRE-EXISTING DIFFERENT DATA")

    result = _copy(src, root, manifest, path)

    assert result.status == "ok"
    # Did not clobber the pre-existing file.
    assert pre.read_bytes() == b"PRE-EXISTING DIFFERENT DATA"
    # Got a _2 variant.
    assert "_2" in Path(result.dest_path).stem
    dest = root.backup_dir / result.dest_path
    assert _blake3_hex(dest.read_bytes()) == _blake3_hex(content)


# ---------------------------------------------------------------------------
# Re-read fallback path
# ---------------------------------------------------------------------------


def test_reread_verify_fallback_path(tmp_path: Path, monkeypatch) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    content = b"fallback" * 1000
    path = "/DCIM/100APPLE/IMG_0006.JPG"
    src.add_file(path, content)

    calls: list[str] = []
    orig = copier._reread_unbuffered

    def boom(path_arg, size):  # force the unbuffered path to fail
        calls.append("unbuffered")
        raise OSError("no unbuffered support (simulated)")

    monkeypatch.setattr(copier, "_reread_unbuffered", boom)

    result = _copy(src, root, manifest, path)

    assert result.status == "ok"
    assert calls == ["unbuffered"]  # tried unbuffered, then fell back
    dest = root.backup_dir / result.dest_path
    assert _blake3_hex(dest.read_bytes()) == _blake3_hex(content)


# ---------------------------------------------------------------------------
# Dedup
# ---------------------------------------------------------------------------


def test_duplicate_content_records_row_without_second_copy(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    content = b"shared bytes" * 200
    p1 = "/DCIM/100APPLE/IMG_0007.JPG"
    p2 = "/DCIM/101APPLE/IMG_0008.JPG"
    src.add_file(p1, content)
    src.add_file(p2, content)

    r1 = _copy(src, root, manifest, p1)
    assert r1.status == "ok" and r1.outcome == "copied"

    events: list[object] = []
    r2 = _copy(src, root, manifest, p2, events=events.append)
    assert r2.status == "ok"
    assert r2.outcome == "duplicate"
    # Points at the first file's dest.
    assert r2.dest_path == r1.dest_path
    # Only one physical file with that content.
    all_files = [p for p in root.backup_dir.rglob("*") if p.is_file()]
    matching = [p for p in all_files if _blake3_hex(p.read_bytes()) == _blake3_hex(content)]
    assert len(matching) == 1
    assert any(isinstance(e, FileCopied) and e.outcome == "duplicate" for e in events)


# ---------------------------------------------------------------------------
# Adopt existing same-hash file (decision 2)
# ---------------------------------------------------------------------------


def test_adopts_existing_same_hash_file(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    content = b"adopt-me" * 300
    path = "/DCIM/100APPLE/IMG_0009.JPG"
    src.add_file(path, content, mtime=1_700_000_000.0)

    # Pre-create a file at the target name with the SAME content, but NO
    # manifest row (so find_by_hash won't short-circuit).
    sf = _source_file(src, path)
    folder = manifest.get_device_folder(src.device_id(), src.device_name())
    target_rel = copier._planned_dest_path(root, folder, sf, "mtime")
    pre = root.backup_dir / target_rel
    pre.parent.mkdir(parents=True, exist_ok=True)
    pre.write_bytes(content)

    result = _copy(src, root, manifest, path)

    assert result.status == "ok"
    assert result.outcome == "adopted"
    # Adopted the existing file: no `_2`, same relative path.
    assert result.dest_path == target_rel
    # Still exactly one copy.
    matching = [
        p for p in root.backup_dir.rglob("*")
        if p.is_file() and _blake3_hex(p.read_bytes()) == _blake3_hex(content)
    ]
    assert len(matching) == 1


# ---------------------------------------------------------------------------
# LSS_FAULT hook
# ---------------------------------------------------------------------------


def test_fault_hook_fires_registered_callback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LSS_FAULT", "after_fsync")
    fired: list[str] = []
    copier.set_fault_handler(lambda point: fired.append(point))
    try:
        copier._fire_fault("before_commit")  # not the armed point -> nothing
        assert fired == []
        copier._fire_fault("after_fsync")  # armed point -> fires
        assert fired == ["after_fsync"]
    finally:
        copier.set_fault_handler(None)


def test_fault_hook_noop_when_unset(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("LSS_FAULT", raising=False)
    # No handler, no env: must be a silent no-op (does not raise/exit).
    copier._fire_fault("after_fsync")
    copier._fire_fault("after_rename")
