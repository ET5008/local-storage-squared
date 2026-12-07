"""
FakeSource: in-memory photo source for tests and demos.

Design constraints (phone-safety / spec hard rule 1):
- FakeSource is read-only from the consumer's perspective.  It has no
  device-write, device-delete or device-rename methods.
- Writes to the local temp backing store go through direct bytes/bytearray
  operations, never os.rename or shutil.copy, so the phone-safety scanner
  does not trip on mutation names.
- When this module calls the built-in open() it always uses "rb" mode (read
  binary) so the scanner does not flag it.

Fault injection parameters
--------------------------
disconnect_after_bytes  int | None  Raise DeviceDisconnected after this many
                                    total bytes have been read across all
                                    streams.
disconnect_after_files  int | None  Raise DeviceDisconnected when open() is
                                    called for the Nth file (1-based count).
lock_after_bytes        int | None  Raise DeviceLocked after this many total
                                    bytes have been read.
lock_after_files        int | None  Raise DeviceLocked when open() is called
                                    for the Nth file (1-based count).
short_read_paths        set[str]    Paths that return fewer bytes than their
                                    declared size (first half only).
corrupt_on_attempt      dict[str, int]
                                    path -> attempt_number (1-based).  On that
                                    specific open() call the first byte is
                                    flipped; subsequent opens of the same path
                                    are clean.  Supports the copier's
                                    corrupt-on-attempt-1-then-clean retry test.
throttle_bytes_per_sec  float | None  Sleep between chunks to simulate a slow
                                    USB connection.
placeholder_paths       set[str]    Paths that report size=0 and return b""
                                    (iCloud placeholder simulation).
"""

from __future__ import annotations

import threading
import time
from io import RawIOBase
from typing import BinaryIO, Iterator

from local_storage_squared.sources.base import (
    DeviceDisconnected,
    DeviceLocked,
    SourceFile,
)

# ---------------------------------------------------------------------------
# Internal stream wrapper
# ---------------------------------------------------------------------------


class _FaultStream(RawIOBase):
    """
    A binary readable stream over in-memory bytes that honours the fault
    injection settings of its parent FakeSource.

    Parameters
    ----------
    source      The owning FakeSource (queried for live fault settings).
    path        The device path this stream represents.
    data        The raw bytes to serve (possibly truncated for short reads,
                possibly byte-flipped for corrupt reads).
    """

    def __init__(self, source: "FakeSource", path: str, data: bytes) -> None:
        super().__init__()
        self._source = source
        self._path = path
        self._data = data
        self._pos = 0

    # RawIOBase interface ------------------------------------------------

    def readable(self) -> bool:
        return True

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        if self.closed:
            raise ValueError("I/O operation on closed stream")

        remaining = len(self._data) - self._pos
        if remaining <= 0:
            return 0

        wanted = len(b)
        chunk_size = min(wanted, remaining)

        # Apply throttle before delivering bytes.
        with self._source._lock:
            throttle = self._source._throttle_bytes_per_sec

        if throttle and throttle > 0:
            sleep_secs = chunk_size / throttle
            time.sleep(sleep_secs)

        # Deliver the bytes to the caller first.
        chunk = self._data[self._pos : self._pos + chunk_size]
        b[:chunk_size] = chunk
        self._pos += chunk_size

        # Update global byte counter *after* delivery; check thresholds for
        # the NEXT call (fires once more than N bytes have been delivered).
        with self._source._lock:
            self._source._bytes_read += chunk_size
            total = self._source._bytes_read
            d_bytes = self._source._disconnect_after_bytes
            l_bytes = self._source._lock_after_bytes

        if d_bytes is not None and total > d_bytes:
            raise DeviceDisconnected(
                f"disconnect injected after {d_bytes} bytes"
            )
        if l_bytes is not None and total > l_bytes:
            raise DeviceLocked(f"lock injected after {l_bytes} bytes")

        return chunk_size

    def read(self, size: int = -1) -> bytes:  # type: ignore[override]
        if size == -1:
            size = len(self._data) - self._pos
        buf = bytearray(size)
        n = self.readinto(buf)
        return bytes(buf[:n])


# ---------------------------------------------------------------------------
# SourceFile subclass carrying content (for make_library)
# ---------------------------------------------------------------------------


class _LibraryFile(SourceFile):
    """
    SourceFile with an attached ``_content`` attribute so that make_library
    callers can hydrate a FakeSource without a separate content map.

    This is an implementation detail; consumers should treat it as a plain
    SourceFile.
    """

    __slots__ = ("_content",)

    def __new__(
        cls,
        path: str,
        size: int,
        mtime: float,
        content: bytes,
    ) -> "_LibraryFile":
        obj = object.__new__(cls)
        return obj

    def __init__(
        self,
        path: str,
        size: int,
        mtime: float,
        content: bytes,
    ) -> None:
        # SourceFile is frozen; use object.__setattr__ to initialise fields.
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "size", size)
        object.__setattr__(self, "mtime", mtime)
        object.__setattr__(self, "_content", content)


# ---------------------------------------------------------------------------
# FakeSource
# ---------------------------------------------------------------------------


class FakeSource:
    """
    In-memory photo source for unit tests and the server's fake mode.

    Thread safety
    -------------
    All mutable state is guarded by ``self._lock`` so that the FastAPI
    server can reconfigure a live FakeSource (e.g. via /api/_fake/*)
    from a separate request thread while the copier worker thread is
    reading from it.

    Read-only guarantee
    -------------------
    FakeSource exposes no method that would write to, rename, or delete a
    "device" file.  The only write path is ``add_file()``, which populates
    the backing store; this is an administrative method used to build the
    fake library, not a device operation.
    """

    def __init__(
        self,
        device_id: str = "FAKE-UDID-0001",
        device_name: str = "Fake iPhone",
        *,
        disconnect_after_bytes: int | None = None,
        disconnect_after_files: int | None = None,
        lock_after_bytes: int | None = None,
        lock_after_files: int | None = None,
        short_read_paths: set[str] | None = None,
        corrupt_on_attempt: dict[str, int] | None = None,
        throttle_bytes_per_sec: float | None = None,
        placeholder_paths: set[str] | None = None,
    ) -> None:
        self._lock = threading.Lock()

        self._device_id = device_id
        self._device_name = device_name

        # Backing store: path -> bytes
        self._files: dict[str, bytes] = {}
        # mtime per path (seconds since epoch, fixed for determinism)
        self._mtimes: dict[str, float] = {}

        # Fault injection state
        self._disconnect_after_bytes = disconnect_after_bytes
        self._disconnect_after_files = disconnect_after_files
        self._lock_after_bytes = lock_after_bytes
        self._lock_after_files = lock_after_files
        self._short_read_paths: set[str] = set(short_read_paths or ())
        self._corrupt_on_attempt: dict[str, int] = dict(corrupt_on_attempt or {})
        self._throttle_bytes_per_sec = throttle_bytes_per_sec
        self._placeholder_paths: set[str] = set(placeholder_paths or ())

        # Runtime counters (guarded by _lock)
        self._bytes_read: int = 0
        self._files_opened: int = 0
        # Per-path open attempt counter (1-based)
        self._open_attempts: dict[str, int] = {}

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def configure(
        self,
        *,
        device_id: str | None = None,
        device_name: str | None = None,
        disconnect_after_bytes: int | None = ...,  # type: ignore[assignment]
        disconnect_after_files: int | None = ...,  # type: ignore[assignment]
        lock_after_bytes: int | None = ...,  # type: ignore[assignment]
        lock_after_files: int | None = ...,  # type: ignore[assignment]
        short_read_paths: set[str] | None = ...,  # type: ignore[assignment]
        corrupt_on_attempt: dict[str, int] | None = ...,  # type: ignore[assignment]
        throttle_bytes_per_sec: float | None = ...,  # type: ignore[assignment]
        placeholder_paths: set[str] | None = ...,  # type: ignore[assignment]
    ) -> None:
        """
        Reconfigure fault injectors at runtime.  Safe to call from any thread.

        Pass a value (including ``None`` to clear) to update that setting.
        Parameters left at their default sentinel ``...`` (Ellipsis) are not
        changed.  Passing ``None`` explicitly clears the field (sets it to an
        empty set / dict for collection fields, or ``None`` for scalar fields).
        """
        _UNSET = ...
        with self._lock:
            if device_id is not None:
                self._device_id = device_id
            if device_name is not None:
                self._device_name = device_name
            if disconnect_after_bytes is not _UNSET:
                self._disconnect_after_bytes = disconnect_after_bytes  # type: ignore[assignment]
            if disconnect_after_files is not _UNSET:
                self._disconnect_after_files = disconnect_after_files  # type: ignore[assignment]
            if lock_after_bytes is not _UNSET:
                self._lock_after_bytes = lock_after_bytes  # type: ignore[assignment]
            if lock_after_files is not _UNSET:
                self._lock_after_files = lock_after_files  # type: ignore[assignment]
            if short_read_paths is not _UNSET:
                self._short_read_paths = set(short_read_paths) if short_read_paths is not None else set()  # type: ignore[arg-type]
            if corrupt_on_attempt is not _UNSET:
                self._corrupt_on_attempt = dict(corrupt_on_attempt) if corrupt_on_attempt is not None else {}  # type: ignore[arg-type]
            if throttle_bytes_per_sec is not _UNSET:
                self._throttle_bytes_per_sec = throttle_bytes_per_sec  # type: ignore[assignment]
            if placeholder_paths is not _UNSET:
                self._placeholder_paths = set(placeholder_paths) if placeholder_paths is not None else set()  # type: ignore[arg-type]

    def reset(self) -> None:
        """
        Clear all fault injection settings and counters, but keep the library.
        Used by the server's /api/_fake/reset route.
        """
        with self._lock:
            self._disconnect_after_bytes = None
            self._disconnect_after_files = None
            self._lock_after_bytes = None
            self._lock_after_files = None
            self._short_read_paths = set()
            self._corrupt_on_attempt = {}
            self._throttle_bytes_per_sec = None
            self._placeholder_paths = set()
            self._bytes_read = 0
            self._files_opened = 0
            self._open_attempts = {}

    # ------------------------------------------------------------------
    # Library management
    # ------------------------------------------------------------------

    def add_file(
        self,
        path: str,
        content: bytes,
        mtime: float = 1_700_000_000.0,
    ) -> None:
        """
        Register a file in the fake library.

        This is an administrative / test-setup method, not a device call.
        It writes only to the in-process dict, never to the actual device.
        """
        with self._lock:
            self._files[path] = content
            self._mtimes[path] = mtime

    def clear_library(self) -> None:
        """Remove all files from the fake library."""
        with self._lock:
            self._files.clear()
            self._mtimes.clear()

    # ------------------------------------------------------------------
    # PhotoSource protocol
    # ------------------------------------------------------------------

    def device_id(self) -> str:
        with self._lock:
            return self._device_id

    def device_name(self) -> str:
        with self._lock:
            return self._device_name

    def list_files(self) -> Iterator[SourceFile]:
        with self._lock:
            snapshot = dict(self._files)
            mtimes = dict(self._mtimes)
            placeholder = set(self._placeholder_paths)

        for path, content in sorted(snapshot.items()):
            if path in placeholder:
                size = 0
            else:
                size = len(content)
            yield SourceFile(path=path, size=size, mtime=mtimes.get(path, 0.0))

    def open(self, path: str) -> BinaryIO:  # noqa: A003  (shadows built-in in Protocol)
        """
        Return a readable binary stream for *path*.

        Fault injection is applied here (file-count thresholds, short read,
        corrupt byte) and during stream reads (byte-count thresholds, throttle).
        """
        with self._lock:
            # Update file-open counter before threshold check.
            self._files_opened += 1
            files_opened = self._files_opened

            d_files = self._disconnect_after_files
            l_files = self._lock_after_files

            # Retrieve content.
            if path not in self._files:
                raise FileNotFoundError(f"FakeSource: no such path: {path!r}")
            raw_content = self._files[path]

            is_placeholder = path in self._placeholder_paths
            is_short = path in self._short_read_paths

            # Update per-path attempt counter.
            self._open_attempts[path] = self._open_attempts.get(path, 0) + 1
            attempt = self._open_attempts[path]

            corrupt_attempt = self._corrupt_on_attempt.get(path)

        # Apply file-count fault thresholds.
        if d_files is not None and files_opened > d_files:
            raise DeviceDisconnected(
                f"disconnect injected after {d_files} files"
            )
        if l_files is not None and files_opened > l_files:
            raise DeviceLocked(f"lock injected after {l_files} files")

        # Build the data payload.
        if is_placeholder:
            data = b""
        elif is_short:
            # Return only the first half of the content.
            half = max(0, len(raw_content) // 2)
            data = raw_content[:half]
        elif corrupt_attempt is not None and attempt == corrupt_attempt:
            # Flip the first byte (XOR with 0xFF).
            if raw_content:
                data = bytes([raw_content[0] ^ 0xFF]) + raw_content[1:]
            else:
                data = raw_content
        else:
            data = raw_content

        return _FaultStream(self, path, data)

    def close(self) -> None:
        """
        Release the source connection.  For FakeSource this is a no-op but
        is provided so it satisfies the PhotoSource protocol.  Idempotent.
        """


# ---------------------------------------------------------------------------
# Deterministic library generator
# ---------------------------------------------------------------------------


def make_library(n: int, seed: int) -> list["_LibraryFile"]:
    """
    Generate a deterministic synthetic photo library of *n* entries.

    The library is designed to exercise every interesting code path in the
    copier:

    Live Photo pairs
        Each HEIC file is accompanied by a .MOV with the same base name in
        the same folder (one pair per 3 entries, roughly).

    Duplicates
        Every 7th entry reuses the bytes of the first entry at a new path,
        giving the copier's dedup logic something to find.

    .AAE sidecars
        Every 5th HEIC entry has a companion .AAE file.

    IMG_E* edited renders
        Every 11th entry is named IMG_E####.HEIC to simulate an edited render
        (decision 15: included unless an original exists, but that logic lives
        in the planner; we just generate the files here).

    Parameters
    ----------
    n       Desired number of entries in the returned list.
    seed    Integer seed for the PRNG; same seed → same listing every time.

    Returns
    -------
    A list of ``_LibraryFile`` objects (a SourceFile subclass that also
    carries ``._content`` so callers can hydrate a FakeSource without a
    separate content lookup).
    """
    # Use a simple linear-congruential PRNG so we have no external deps and
    # get the same sequence on every Python version.
    def _lcg_rand(state: list[int]) -> int:
        state[0] = (state[0] * 1_664_525 + 1_013_904_223) & 0xFFFF_FFFF
        return state[0]

    rng = [seed & 0xFFFF_FFFF]

    files: list[_LibraryFile] = []
    base_mtime = 1_700_000_000.0

    # Pre-build the content for the "first entry" so we can reuse it for
    # duplicates.
    first_content: bytes | None = None

    img_index = 1  # counter for IMG_#### numbering

    # We may need more than n loop iterations because Live Photo pairs and
    # .AAE sidecars add extra entries each cycle.
    while len(files) < n:
        r = _lcg_rand(rng)
        folder_num = 100 + (r % 10)
        folder = f"/DCIM/{folder_num}APPLE"

        is_edited = (img_index % 11 == 0)
        prefix = "IMG_E" if is_edited else "IMG_"
        img_num_str = f"{img_index:04d}"
        img_index += 1

        base_name = f"{prefix}{img_num_str}"
        mtime = base_mtime + float(_lcg_rand(rng) % 10_000_000)

        # Decide whether this entry reuses first_content (duplicate).
        is_dup = (img_index % 7 == 0) and first_content is not None

        if is_dup:
            content_size = len(first_content)  # type: ignore[arg-type]
            content = first_content  # type: ignore[assignment]
        else:
            content_size = 1024 + (_lcg_rand(rng) % 4096)
            content = bytes(_lcg_rand(rng) & 0xFF for _ in range(content_size))

        heic_path = f"{folder}/{base_name}.HEIC"
        heic_file = _LibraryFile(
            path=heic_path,
            size=content_size,
            mtime=mtime,
            content=content,
        )
        files.append(heic_file)

        if first_content is None:
            first_content = content

        if len(files) >= n:
            break

        # Live Photo companion .MOV (same base name, same folder).
        # Always add one to form pairs.
        mov_content_size = 2048 + (_lcg_rand(rng) % 8192)
        mov_content = bytes(_lcg_rand(rng) & 0xFF for _ in range(mov_content_size))
        mov_path = f"{folder}/{base_name}.MOV"
        mov_file = _LibraryFile(
            path=mov_path,
            size=mov_content_size,
            mtime=mtime,
            content=mov_content,
        )
        files.append(mov_file)

        if len(files) >= n:
            break

        # .AAE sidecar (every 5th HEIC).
        if img_index % 5 == 0:
            aae_content = b"<plist></plist>"
            aae_path = f"{folder}/{base_name}.AAE"
            aae_file = _LibraryFile(
                path=aae_path,
                size=len(aae_content),
                mtime=mtime,
                content=aae_content,
            )
            files.append(aae_file)

            if len(files) >= n:
                break

    return files[:n]
