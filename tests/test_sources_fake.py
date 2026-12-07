"""
Tests for local_storage_squared/sources/fake.py.

Covers every injection type and the make_library generator.

Test groups
-----------
Structural:
  test_fake_source_device_id
  test_fake_source_device_name
  test_fake_source_list_files
  test_fake_source_open_read
  test_fake_source_close

Injection — disconnect:
  test_inject_disconnect_after_n_bytes
  test_inject_disconnect_after_n_files

Injection — lock:
  test_inject_lock_after_n_bytes
  test_inject_lock_after_n_files

Injection — short read:
  test_inject_short_read_on_path

Injection — corrupt byte (attempt-N):
  test_inject_corrupt_on_attempt_1_then_clean
  test_inject_corrupt_specific_attempt

Injection — throttle:
  test_inject_throttle_bytes_per_sec

Injection — zero-size placeholder:
  test_inject_zero_size_placeholder

make_library:
  test_make_library_determinism
  test_make_library_contains_live_photo_pairs
  test_make_library_contains_duplicates
  test_make_library_contains_aae_files
  test_make_library_contains_img_e_files

Thread safety:
  test_reconfigure_from_another_thread
"""

from __future__ import annotations

import threading
import time
from io import RawIOBase
from pathlib import PurePosixPath
from typing import BinaryIO

import pytest

from local_storage_squared.sources.base import (
    DeviceDisconnected,
    DeviceLocked,
    SourceFile,
)
from local_storage_squared.sources.fake import FakeSource, make_library


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _add_file(src: FakeSource, path: str, content: bytes) -> None:
    """Convenience: register one file in the FakeSource's library."""
    src.add_file(path, content)


def _read_all(bio: BinaryIO, chunk: int = 4096) -> bytes:
    """Read a BinaryIO object fully in chunks."""
    buf = bytearray()
    while True:
        data = bio.read(chunk)
        if not data:
            break
        buf.extend(data)
    return bytes(buf)


# ---------------------------------------------------------------------------
# Structural tests
# ---------------------------------------------------------------------------


def test_fake_source_device_id() -> None:
    src = FakeSource(device_id="UDID-001", device_name="Alice's iPhone")
    assert src.device_id() == "UDID-001"


def test_fake_source_device_name() -> None:
    src = FakeSource(device_id="UDID-001", device_name="Alice's iPhone")
    assert src.device_name() == "Alice's iPhone"


def test_fake_source_list_files() -> None:
    src = FakeSource()
    _add_file(src, "/DCIM/100APPLE/IMG_0001.HEIC", b"heic data")
    _add_file(src, "/DCIM/100APPLE/IMG_0001.MOV", b"mov data")
    files = list(src.list_files())
    paths = {f.path for f in files}
    assert "/DCIM/100APPLE/IMG_0001.HEIC" in paths
    assert "/DCIM/100APPLE/IMG_0001.MOV" in paths


def test_fake_source_list_files_has_correct_size() -> None:
    src = FakeSource()
    content = b"x" * 123
    _add_file(src, "/DCIM/IMG.HEIC", content)
    files = list(src.list_files())
    sf = next(f for f in files if f.path == "/DCIM/IMG.HEIC")
    assert sf.size == 123


def test_fake_source_open_read() -> None:
    src = FakeSource()
    content = b"hello world"
    _add_file(src, "/DCIM/IMG.HEIC", content)
    bio = src.open("/DCIM/IMG.HEIC")
    result = bio.read()
    bio.close()
    assert result == content


def test_fake_source_close() -> None:
    """close() must not raise."""
    src = FakeSource()
    src.close()  # idempotent, no error


# ---------------------------------------------------------------------------
# Injection — disconnect
# ---------------------------------------------------------------------------


def test_inject_disconnect_after_n_bytes() -> None:
    """
    disconnect_after_bytes=N: DeviceDisconnected raised after N bytes have
    been read across all open streams.
    """
    content = b"A" * 50
    src = FakeSource(disconnect_after_bytes=20)
    _add_file(src, "/DCIM/IMG.HEIC", content)
    bio = src.open("/DCIM/IMG.HEIC")
    with pytest.raises(DeviceDisconnected):
        _read_all(bio, chunk=8)
    bio.close()


def test_inject_disconnect_after_n_files() -> None:
    """
    disconnect_after_files=N: DeviceDisconnected raised when list_files()
    yields or open() is called after N files have been listed/opened.
    """
    src = FakeSource(disconnect_after_files=1)
    _add_file(src, "/DCIM/IMG_0001.HEIC", b"a")
    _add_file(src, "/DCIM/IMG_0002.HEIC", b"b")

    files = list(src.list_files())
    assert len(files) >= 1

    # Open the first file successfully.
    bio1 = src.open(files[0].path)
    bio1.close()

    # Opening the second file (file count = 2) should raise.
    with pytest.raises(DeviceDisconnected):
        src.open(files[1].path)


# ---------------------------------------------------------------------------
# Injection — lock
# ---------------------------------------------------------------------------


def test_inject_lock_after_n_bytes() -> None:
    """
    lock_after_bytes=N: DeviceLocked raised after N bytes have been read.
    """
    content = b"B" * 50
    src = FakeSource(lock_after_bytes=15)
    _add_file(src, "/DCIM/IMG.HEIC", content)
    bio = src.open("/DCIM/IMG.HEIC")
    with pytest.raises(DeviceLocked):
        _read_all(bio, chunk=8)
    bio.close()


def test_inject_lock_after_n_files() -> None:
    """
    lock_after_files=N: DeviceLocked raised when open() is called after
    N files have already been opened.
    """
    src = FakeSource(lock_after_files=1)
    _add_file(src, "/DCIM/IMG_0001.HEIC", b"a")
    _add_file(src, "/DCIM/IMG_0002.HEIC", b"b")

    files = list(src.list_files())
    bio1 = src.open(files[0].path)
    bio1.close()

    with pytest.raises(DeviceLocked):
        src.open(files[1].path)


# ---------------------------------------------------------------------------
# Injection — short read
# ---------------------------------------------------------------------------


def test_inject_short_read_on_path() -> None:
    """
    short_read_paths: reading a listed file returns fewer bytes than its
    declared size (the SourceFile.size field is the full size, but read()
    returns a truncated payload).
    """
    full_content = b"C" * 100
    src = FakeSource(short_read_paths={"/DCIM/IMG.HEIC"})
    _add_file(src, "/DCIM/IMG.HEIC", full_content)

    # size field still reports full size.
    files = list(src.list_files())
    sf = next(f for f in files if f.path == "/DCIM/IMG.HEIC")
    assert sf.size == 100

    bio = src.open("/DCIM/IMG.HEIC")
    data = _read_all(bio)
    bio.close()

    # Returned data is shorter than declared.
    assert len(data) < 100


def test_configure_none_clears_short_read_paths() -> None:
    """
    configure(short_read_paths=None) must clear a previously set value,
    not silently leave it unchanged.
    """
    full_content = b"X" * 100
    src = FakeSource(short_read_paths={"/DCIM/IMG.HEIC"})
    _add_file(src, "/DCIM/IMG.HEIC", full_content)

    # Confirm short read is active.
    bio = src.open("/DCIM/IMG.HEIC")
    short_data = _read_all(bio)
    bio.close()
    assert len(short_data) < 100, "short_read_paths should be active initially"

    # Clear via configure(short_read_paths=None).
    src.configure(short_read_paths=None)

    # Now should return the full content.
    bio2 = src.open("/DCIM/IMG.HEIC")
    full_data = _read_all(bio2)
    bio2.close()
    assert full_data == full_content, (
        "configure(short_read_paths=None) should have cleared the short-read setting"
    )


# ---------------------------------------------------------------------------
# Injection — corrupt byte (attempt-N)
# ---------------------------------------------------------------------------


def test_inject_corrupt_on_attempt_1_then_clean() -> None:
    """
    corrupt_on_attempt: {path: attempt_number}
    - Attempt 1 (first open) returns corrupt data.
    - Attempt 2 (second open of the same path) returns clean data.
    This models the copier's retry test.
    """
    content = b"D" * 50
    src = FakeSource(corrupt_on_attempt={"/DCIM/IMG.HEIC": 1})
    _add_file(src, "/DCIM/IMG.HEIC", content)

    # First read is corrupt.
    bio1 = src.open("/DCIM/IMG.HEIC")
    corrupt_data = _read_all(bio1)
    bio1.close()
    assert corrupt_data != content, "first attempt should be corrupted"
    assert len(corrupt_data) == len(content), "length should be unchanged"

    # Second read is clean.
    bio2 = src.open("/DCIM/IMG.HEIC")
    clean_data = _read_all(bio2)
    bio2.close()
    assert clean_data == content, "second attempt should be clean"


def test_inject_corrupt_specific_attempt() -> None:
    """
    corrupt_on_attempt: {path: N} only corrupts on the Nth open, not others.
    """
    content = b"E" * 20
    src = FakeSource(corrupt_on_attempt={"/DCIM/IMG.HEIC": 2})
    _add_file(src, "/DCIM/IMG.HEIC", content)

    # Attempt 1: clean.
    bio1 = src.open("/DCIM/IMG.HEIC")
    data1 = _read_all(bio1)
    bio1.close()
    assert data1 == content

    # Attempt 2: corrupt.
    bio2 = src.open("/DCIM/IMG.HEIC")
    data2 = _read_all(bio2)
    bio2.close()
    assert data2 != content

    # Attempt 3: clean again.
    bio3 = src.open("/DCIM/IMG.HEIC")
    data3 = _read_all(bio3)
    bio3.close()
    assert data3 == content


# ---------------------------------------------------------------------------
# Injection — throttle
# ---------------------------------------------------------------------------


def test_inject_throttle_bytes_per_sec() -> None:
    """
    throttle_bytes_per_sec=N: reading N*T bytes takes at least T seconds.
    We use a small value and a short duration to keep the test fast.
    """
    # 500 bytes at 1000 bytes/sec should take ~0.5 s.
    content = b"F" * 500
    src = FakeSource(throttle_bytes_per_sec=1000)
    _add_file(src, "/DCIM/IMG.HEIC", content)

    bio = src.open("/DCIM/IMG.HEIC")
    t0 = time.monotonic()
    data = _read_all(bio, chunk=100)
    elapsed = time.monotonic() - t0
    bio.close()

    assert data == content
    # Allow generous margin: 0.3 s lower bound.
    assert elapsed >= 0.3, f"throttle too fast: elapsed={elapsed:.3f}s"


# ---------------------------------------------------------------------------
# Injection — zero-size placeholder
# ---------------------------------------------------------------------------


def test_inject_zero_size_placeholder() -> None:
    """
    placeholder_paths: the SourceFile for the path has size 0, and reading
    returns empty bytes, modelling an iCloud placeholder.
    """
    content = b"G" * 80
    src = FakeSource(placeholder_paths={"/DCIM/IMG.HEIC"})
    _add_file(src, "/DCIM/IMG.HEIC", content)

    files = list(src.list_files())
    sf = next(f for f in files if f.path == "/DCIM/IMG.HEIC")
    assert sf.size == 0, "placeholder file should report size 0"

    bio = src.open("/DCIM/IMG.HEIC")
    data = bio.read()
    bio.close()
    assert data == b"", "placeholder file should return no bytes"


# ---------------------------------------------------------------------------
# make_library
# ---------------------------------------------------------------------------


def test_make_library_determinism() -> None:
    """Same seed → same listing every time."""
    files_a = make_library(n=20, seed=42)
    files_b = make_library(n=20, seed=42)
    assert [f.path for f in files_a] == [f.path for f in files_b]
    assert [f.size for f in files_a] == [f.size for f in files_b]


def test_make_library_different_seeds_differ() -> None:
    files_a = make_library(n=20, seed=1)
    files_b = make_library(n=20, seed=2)
    # Different seeds should produce different paths (extremely likely).
    assert [f.path for f in files_a] != [f.path for f in files_b]


def test_make_library_contains_live_photo_pairs() -> None:
    """
    At least one HEIC and one MOV in the same folder with the same base name.
    """
    files = make_library(n=30, seed=7)
    by_folder: dict[str, set[str]] = {}
    for f in files:
        p = PurePosixPath(f.path)
        folder = str(p.parent)
        stem = p.stem
        by_folder.setdefault(folder, set()).add(stem)

    # Build path lookup by (folder, stem) → set of suffixes.
    pair_index: dict[tuple[str, str], set[str]] = {}
    for f in files:
        p = PurePosixPath(f.path)
        key = (str(p.parent), p.stem)
        pair_index.setdefault(key, set()).add(p.suffix.lower())

    pairs = [
        key
        for key, suffixes in pair_index.items()
        if ".heic" in suffixes and ".mov" in suffixes
    ]
    assert len(pairs) >= 1, (
        "make_library should contain at least one Live Photo pair "
        "(same folder + base name, .HEIC + .MOV)"
    )


def test_make_library_contains_duplicates() -> None:
    """
    At least two paths with the same byte content (simulates duplicate photos).
    """
    files = make_library(n=30, seed=7)
    # Load a FakeSource to access the bytes.
    src = FakeSource()
    for f in files:
        src.add_file(f.path, f._content)  # type: ignore[attr-defined]

    content_to_paths: dict[bytes, list[str]] = {}
    for f in files:
        content_to_paths.setdefault(f._content, []).append(f.path)  # type: ignore[attr-defined]

    duplicates = {c: ps for c, ps in content_to_paths.items() if len(ps) > 1}
    assert duplicates, (
        "make_library should contain at least one duplicate-content pair"
    )


def test_make_library_contains_aae_files() -> None:
    """At least one .AAE sidecar file in the library."""
    files = make_library(n=30, seed=7)
    aae = [f for f in files if f.path.lower().endswith(".aae")]
    assert aae, "make_library should include .AAE sidecar files"


def test_make_library_contains_img_e_files() -> None:
    """At least one IMG_E* edited-render filename in the library."""
    files = make_library(n=30, seed=7)
    img_e = [
        f
        for f in files
        if PurePosixPath(f.path).name.upper().startswith("IMG_E")
    ]
    assert img_e, "make_library should include IMG_E* edited-render files"


def test_make_library_returns_source_file_list() -> None:
    """make_library returns a list of SourceFile instances."""
    files = make_library(n=10, seed=0)
    assert isinstance(files, list)
    for f in files:
        assert isinstance(f, SourceFile)


# ---------------------------------------------------------------------------
# Thread safety
# ---------------------------------------------------------------------------


def test_reconfigure_from_another_thread() -> None:
    """
    FakeSource can be reconfigured from a background thread while the main
    thread is actively reading from an open stream.

    Strategy: use a throttled stream so the read takes real time, then spin
    up a background thread that calls configure() repeatedly.  The main
    thread reads to completion (or hits a fault).  We just require that the
    combined run finishes without crashing the object (no unhandled exception
    from the lock), and that the final configure() call takes effect.
    """
    # 400 bytes at 4000 bytes/sec → ~0.1 s read; well under 2 s deadline.
    content = b"H" * 400
    src = FakeSource(throttle_bytes_per_sec=4000)
    _add_file(src, "/DCIM/IMG.HEIC", content)

    configure_errors: list[Exception] = []
    read_started = threading.Event()

    def _reconfigure_loop() -> None:
        # Wait until the main thread has started reading, then hammer configure.
        read_started.wait(timeout=2.0)
        for _ in range(20):
            try:
                src.configure(throttle_bytes_per_sec=4000)
            except Exception as exc:  # noqa: BLE001
                configure_errors.append(exc)

    t = threading.Thread(target=_reconfigure_loop, daemon=True)
    t.start()

    bio = src.open("/DCIM/IMG.HEIC")
    read_started.set()
    # Read the stream chunk-by-chunk; it must complete without error.
    result = _read_all(bio, chunk=50)
    bio.close()

    t.join(timeout=2.0)

    assert not configure_errors, f"configure() raised in background thread: {configure_errors}"
    assert result == content, "read result was torn or truncated"

    # Verify a subsequent configure() takes effect (final state observable).
    src.configure(disconnect_after_bytes=10)
    bio2 = src.open("/DCIM/IMG.HEIC")
    with pytest.raises(DeviceDisconnected):
        _read_all(bio2, chunk=8)
    bio2.close()


def test_make_library_load_into_fake_source() -> None:
    """
    make_library() output can be loaded directly into a FakeSource and
    list_files() returns exactly the library entries.
    """
    files = make_library(n=15, seed=99)
    src = FakeSource()
    for f in files:
        src.add_file(f.path, f._content)  # type: ignore[attr-defined]

    listed_paths = {sf.path for sf in src.list_files()}
    lib_paths = {f.path for f in files}
    assert lib_paths == listed_paths
