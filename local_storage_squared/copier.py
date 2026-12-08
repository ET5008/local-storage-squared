"""
copier: stream, hash, verify and commit one source file at a time.

This is the core of the backup (spec run-flow step 7) together with the
spec-gap defaults 1-3 from ``docs/decisions.md``:

  Decision 1  After fsync, re-read the ``.partial`` with OS caching turned off
              (Windows ``FILE_FLAG_NO_BUFFERING`` + sector-aligned reads; fall
              back to a normal read where unsupported, and log it) and compare
              the re-read hash. Also check the byte count equals ``source_size``.
  Decision 2  Rename + DB insert are not atomic. If a file already sits at the
              target name (or a suffixed variant) with the *same hash*, adopt it
              instead of writing a ``_2`` duplicate.
  Decision 3  Workers can collide. Use unique ``staging/<uuid>.partial`` names.
              Dedup, naming, rename and commit are one step under a lock.

Hard rules enforced here
------------------------
- The source is READ-ONLY: we only ever ``source.open(path)`` and read. No
  write/rename/delete call targets the source.
- Every copied file is hash-verified by re-reading the written ``.partial``
  before it counts as backed up. Three verification failures -> ``failed`` row.
- Never overwrite an existing destination file. Same-name different-content
  gets ``_2``/``_3``; same-name same-hash is adopted (decision 2).

Fault-injection hook (for A12 resume/kill tests)
------------------------------------------------
``LSS_FAULT=<point>`` arms a fault at a named point in :func:`copy_one`:
``after_partial_write``, ``after_fsync``, ``after_rename``, ``before_commit``.
When the current point matches the env var, :func:`_fire_fault` either calls a
registered in-process handler (tests use this) or, by default, calls
``os._exit(FAULT_EXIT_CODE)`` to kill the process at exactly that point so A12
can run the CLI in a subprocess and assert a clean resume. See
:func:`set_fault_handler` and :data:`FAULT_POINTS`.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Callable, Iterable

from blake3 import blake3

from local_storage_squared import dates
from local_storage_squared.drive import BackupRoot, safe_file_name, safe_folder_name
from local_storage_squared.events import EventCallback, FileCopied, FileFailed
from local_storage_squared.manifest import Manifest
from local_storage_squared.sources.base import PhotoSource, ShortRead, SourceFile

log = logging.getLogger("local_storage_squared.copier")

# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB streaming/hashing chunk (spec step 6).
MAX_ATTEMPTS = 3  # verification retries before a 'failed' row (spec step 7).
DEFAULT_WORKERS = 3  # worker pool size (spec step 6).
_ALIGN = 4096  # sector alignment for unbuffered reads (decision 1).

UNKNOWN_DATE_FOLDER = "Unknown-date"

# ---------------------------------------------------------------------------
# LSS_FAULT hook
# ---------------------------------------------------------------------------

FAULT_POINTS = (
    "after_partial_write",
    "after_fsync",
    "after_rename",
    "before_commit",
)
FAULT_EXIT_CODE = 137  # distinctive non-zero code for a fault-induced kill.

# Optional in-process handler. When set, _fire_fault calls it instead of
# os._exit; tests register one to observe the point without killing pytest.
_fault_handler: Callable[[str], None] | None = None
_fault_lock = threading.Lock()


def set_fault_handler(handler: Callable[[str], None] | None) -> None:
    """Register (or clear with ``None``) an in-process fault handler.

    When a handler is registered, :func:`_fire_fault` calls it at the armed
    point instead of killing the process. This lets unit tests observe the
    hook; A12's subprocess tests leave it unset so the default ``os._exit``
    fires and the process dies at exactly that point.
    """
    global _fault_handler
    with _fault_lock:
        _fault_handler = handler


def _armed_fault() -> str | None:
    """Return the currently armed ``LSS_FAULT`` point, or ``None``."""
    return os.environ.get("LSS_FAULT") or None


def _fire_fault(point: str) -> None:
    """Fire the fault hook if ``LSS_FAULT`` names *point*.

    Default behaviour (no handler registered): ``os._exit(FAULT_EXIT_CODE)``,
    which terminates the process immediately with no cleanup — exactly what
    A12 needs to simulate a kill mid-copy. If a handler is registered it is
    called with *point* instead (used by unit tests). A no-op when ``LSS_FAULT``
    is unset or names a different point.
    """
    if _armed_fault() != point:
        return
    with _fault_lock:
        handler = _fault_handler
    if handler is not None:
        handler(point)
        return
    # No handler: kill the process here, now, with no cleanup.
    os._exit(FAULT_EXIT_CODE)


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class CopyResult:
    """Outcome of :func:`copy_one` for a single source file.

    ``status`` is ``"ok"`` or ``"failed"``. On success ``outcome`` is one of
    ``"copied"`` / ``"duplicate"`` / ``"adopted"`` and ``dest_path`` /
    ``content_hash`` are set. On failure ``reason`` is ``"verify"`` or
    ``"short_read"`` and ``dest_path`` / ``content_hash`` are ``None``.
    """

    source_path: str
    status: str  # "ok" | "failed"
    outcome: str | None = None  # "copied" | "duplicate" | "adopted"
    reason: str | None = None  # "verify" | "short_read"
    dest_path: str | None = None  # relative to PhoneBackup
    content_hash: str | None = None
    attempts: int = 0
    size: int = 0


# ---------------------------------------------------------------------------
# Destination naming
# ---------------------------------------------------------------------------


def _date_folder(sf: SourceFile) -> tuple[str, str]:
    """Return ``(date_folder_rel, source_name)`` for *sf*.

    Resolves the capture date (EXIF/QuickTime, else mtime, else Unknown-date)
    and builds the ``YYYY/YYYY-MM`` layout. The capture-date reader needs a
    path on disk, which we do not have for the source bytes here, so folder
    placement uses mtime (or Unknown-date); EXIF/QuickTime refinement is the
    core/planner's job. The copier's job is a safe, deterministic placement.
    """
    name = sf.path.replace("\\", "/").rsplit("/", 1)[-1]
    ext = ("." + name.rsplit(".", 1)[-1]) if "." in name else ""
    dt, _source = dates.capture_date(Path(sf.path), ext, sf.mtime)
    if dt is None:
        return UNKNOWN_DATE_FOLDER, name
    year = f"{dt.year:04d}"
    month = f"{dt.year:04d}-{dt.month:02d}"
    return f"{year}/{month}", name


def _planned_dest_path(
    backup_root: BackupRoot,
    device_folder: str,
    sf: SourceFile,
    _date_source_hint: str = "",
) -> str:
    """Return the *un-suffixed* destination path (relative to PhoneBackup).

    This is the first-choice name, before any ``_2``/``_3`` collision
    handling. Exposed for tests that need to pre-create a file at the target.
    """
    date_rel, name = _date_folder(sf)
    safe_name = safe_file_name(name)
    parts = [safe_folder_name(device_folder)] + date_rel.split("/") + [safe_name]
    return "/".join(parts)


def _split_name(rel_path: str) -> tuple[str, str, str]:
    """Split ``folder/stem.ext`` into ``(folder, stem, ext)`` (ext incl. dot)."""
    folder, _, name = rel_path.rpartition("/")
    if "." in name:
        stem, _, ext = name.rpartition(".")
        return folder, stem, "." + ext
    return folder, name, ""


def _suffixed(folder: str, stem: str, ext: str, n: int) -> str:
    """Build a relative dest path with a ``_n`` suffix (n>=2 adds a suffix)."""
    name = stem if n <= 1 else f"{stem}_{n}"
    rel = f"{name}{ext}"
    return f"{folder}/{rel}" if folder else rel


# ---------------------------------------------------------------------------
# Streaming + hashing
# ---------------------------------------------------------------------------


def _stream_to_partial(
    stream: BinaryIO,
    partial_path: Path,
    expected_size: int,
) -> tuple[str, int]:
    """Stream *stream* into *partial_path* in 4 MB chunks, hashing as we go.

    Returns ``(blake3_hex, bytes_written)``. Flushes and ``os.fsync`` the file
    before returning so the decision-1 re-read sees durable bytes. Raises
    :class:`ShortRead` if fewer than *expected_size* bytes arrive.
    """
    hasher = blake3()
    written = 0
    with open(partial_path, "wb") as out:
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            out.write(chunk)
            written += len(chunk)
        out.flush()
        _fire_fault("after_partial_write")
        os.fsync(out.fileno())
        _fire_fault("after_fsync")

    if written != expected_size:
        raise ShortRead(
            f"expected {expected_size} bytes, got {written} for partial "
            f"{partial_path.name}"
        )
    return hasher.hexdigest(), written


# ---------------------------------------------------------------------------
# Re-read verification (decision 1)
# ---------------------------------------------------------------------------


def _reread_hash(partial_path: Path, size: int) -> str:
    """Re-read *partial_path* with OS caching off and return its BLAKE3 hex.

    Tries the unbuffered path first (decision 1); on any failure logs a line
    and falls back to a plain buffered re-read so verification still happens
    (and is testable on non-Windows hosts).
    """
    try:
        return _reread_unbuffered(partial_path, size)
    except Exception as exc:  # noqa: BLE001 - any failure -> buffered fallback
        log.info(
            "unbuffered re-read unavailable for %s (%s); falling back to a "
            "buffered re-read for hash verification",
            partial_path.name,
            exc,
        )
        return _reread_buffered(partial_path)


def _verify_source_hash(source: PhotoSource, sf: SourceFile) -> str:
    """Re-read the source once more and return its BLAKE3 hex.

    A second independent read of the source. On a clean source this matches the
    write-pass hash; a transient bad read (modelled by FakeSource's
    corrupt-on-attempt injection) yields a different hash and triggers a retry.
    Any read error or short read is surfaced as a sentinel that will not match
    the write hash, so the attempt retries rather than committing bad bytes.
    """
    try:
        stream = source.open(sf.path)
    except Exception:  # noqa: BLE001 - treat as a failed verify -> retry
        return "<source-reopen-failed>"
    try:
        hasher = blake3()
        total = 0
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            total += len(chunk)
    except Exception:  # noqa: BLE001 - mid-stream error -> retry
        return "<source-reread-error>"
    finally:
        _close_quietly(stream)
    if total != sf.size:
        return "<source-reread-short>"
    return hasher.hexdigest()


def _reread_buffered(partial_path: Path) -> str:
    """Plain buffered re-read + hash (the fallback path, decision 1)."""
    hasher = blake3()
    with open(partial_path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _reread_unbuffered(partial_path: Path, size: int) -> str:
    """Re-read with ``FILE_FLAG_NO_BUFFERING`` (Windows) + aligned reads.

    Raises ``OSError`` / ``NotImplementedError`` on hosts that do not support
    it; the caller falls back to :func:`_reread_buffered`. Reads in
    sector-aligned (4 KiB) chunks because unbuffered I/O requires aligned
    buffer sizes and offsets, then hashes exactly *size* bytes.
    """
    import ctypes

    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise NotImplementedError("FILE_FLAG_NO_BUFFERING is Windows-only")

    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x00000001
    OPEN_EXISTING = 3
    FILE_FLAG_NO_BUFFERING = 0x20000000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    kernel32 = windll.kernel32
    handle = kernel32.CreateFileW(
        ctypes.c_wchar_p(str(partial_path)),
        GENERIC_READ,
        FILE_SHARE_READ,
        None,
        OPEN_EXISTING,
        FILE_FLAG_NO_BUFFERING,
        None,
    )
    if handle == INVALID_HANDLE_VALUE or handle is None:
        raise OSError(
            ctypes.get_last_error(),
            f"CreateFileW(FILE_FLAG_NO_BUFFERING) failed for {partial_path}",
        )
    try:
        hasher = blake3()
        remaining = size
        # Aligned buffer: a multiple of the sector size.
        buf = ctypes.create_string_buffer(CHUNK_SIZE)
        read_n = ctypes.c_ulong(0)
        total = 0
        while total < size:
            want = size - total
            to_read = _round_up(min(CHUNK_SIZE, want))
            ok = kernel32.ReadFile(
                handle, buf, to_read, ctypes.byref(read_n), None
            )
            if not ok:
                raise OSError(
                    ctypes.get_last_error(),
                    f"ReadFile(unbuffered) failed for {partial_path}",
                )
            n = read_n.value
            if n == 0:
                break
            # Aligned reads may over-read the tail; the real file size caps it.
            usable = min(n, size - total)
            hasher.update(buf.raw[:usable])
            total += usable
            remaining -= usable
        if total != size:
            raise OSError(
                f"unbuffered re-read got {total} bytes, expected {size}"
            )
        return hasher.hexdigest()
    finally:
        kernel32.CloseHandle(handle)


def _round_up(n: int) -> int:
    """Round *n* up to the next multiple of the alignment unit (>= one unit)."""
    if n <= 0:
        return _ALIGN
    return ((n + _ALIGN - 1) // _ALIGN) * _ALIGN


# ---------------------------------------------------------------------------
# copy_one
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _captured_at_iso(sf: SourceFile) -> str | None:
    name = sf.path.replace("\\", "/").rsplit("/", 1)[-1]
    ext = ("." + name.rsplit(".", 1)[-1]) if "." in name else ""
    dt, _src = dates.capture_date(Path(sf.path), ext, sf.mtime)
    return dt.isoformat() if dt is not None else None


def copy_one(
    *,
    source: PhotoSource,
    source_file: SourceFile,
    manifest: Manifest,
    backup_root: BackupRoot,
    device_folder: str,
    commit_lock: threading.Lock,
    events: EventCallback | None = None,
) -> CopyResult:
    """Copy one source file (spec step 7 + decisions 1-3).

    Streams the source into ``staging/<uuid>.partial`` while hashing in the
    same pass, checks the byte count, fsyncs, re-reads with OS caching off and
    compares the hash. Up to :data:`MAX_ATTEMPTS` attempts; a short read or
    persistent hash mismatch becomes a ``failed`` row. On success, under
    *commit_lock*: dedup by hash, choose a non-clobbering name (adopting a
    same-hash file per decision 2), rename and upsert+commit in one step.

    The source is only ever read. The destination is never overwritten.
    """
    sf = source_file
    device_id = source.device_id()
    attempts = 0
    last_detail = ""

    while attempts < MAX_ATTEMPTS:
        attempts += 1
        partial = backup_root.staging_dir / f"{uuid.uuid4().hex}.partial"
        try:
            stream = source.open(sf.path)
        except ShortRead as exc:
            _cleanup(partial)
            return _fail(
                manifest, commit_lock, sf, device_id,
                "short_read", attempts, str(exc), events,
            )

        try:
            try:
                write_hash, _ = _stream_to_partial(stream, partial, sf.size)
            finally:
                _close_quietly(stream)
        except ShortRead as exc:
            # Byte-count mismatch: a short read (iCloud placeholder / optimized
            # storage), not drive corruption. Do not retry; record a failure.
            _cleanup(partial)
            return _fail(
                manifest, commit_lock, sf, device_id,
                "short_read", attempts, str(exc), events,
            )

        # Decision 1: re-read the written .partial with OS caching off and
        # confirm the drive stored exactly what we hashed (catches a bad write
        # to the drive).
        drive_hash = _reread_hash(partial, sf.size)
        if drive_hash != write_hash:
            last_detail = (
                f"drive verify mismatch on attempt {attempts}: "
                f"wrote {write_hash[:12]}..., re-read {drive_hash[:12]}..."
            )
            log.warning("%s: %s", sf.path, last_detail)
            _cleanup(partial)
            continue  # retry

        # Independent source re-read: confirm the bytes we streamed were a true
        # read of the source, not a one-off bad read off the phone/cable. A
        # second clean read yields the same hash; a flaky read differs and we
        # retry. (This is what makes a transient read corruption recoverable
        # and a persistent one fail after MAX_ATTEMPTS.)
        verify_hash = _verify_source_hash(source, sf)
        if verify_hash != write_hash:
            last_detail = (
                f"source verify mismatch on attempt {attempts}: "
                f"wrote {write_hash[:12]}..., re-read {verify_hash[:12]}..."
            )
            log.warning("%s: %s", sf.path, last_detail)
            _cleanup(partial)
            continue  # retry

        # Verified. Commit under the lock (dedup / name / rename / upsert).
        return _commit(
            manifest=manifest,
            backup_root=backup_root,
            commit_lock=commit_lock,
            sf=sf,
            device_id=device_id,
            device_folder=device_folder,
            content_hash=write_hash,
            partial=partial,
            attempts=attempts,
            events=events,
        )

    # Exhausted attempts: persistent verification failure.
    return _fail(
        manifest, commit_lock, sf, device_id, "verify", attempts, last_detail, events
    )


def _commit(
    *,
    manifest: Manifest,
    backup_root: BackupRoot,
    commit_lock: threading.Lock,
    sf: SourceFile,
    device_id: str,
    device_folder: str,
    content_hash: str,
    partial: Path,
    attempts: int,
    events: EventCallback | None,
) -> CopyResult:
    """Dedup / name / rename / upsert / commit under the commit lock.

    Everything from find-by-hash to the DB commit happens under one lock so two
    workers cannot race on the same name or hash (decision 3).
    """
    with commit_lock:
        _fire_fault("before_commit")
        # Dedup: content already on the drive -> record a row, no second copy.
        existing = manifest.find_by_hash(content_hash)
        if existing is not None:
            _cleanup(partial)
            dest_path = existing["dest_path"]
            manifest.upsert_file(
                device_id=device_id,
                source_path=sf.path,
                source_size=sf.size,
                source_mtime=int(sf.mtime),
                content_hash=content_hash,
                dest_path=dest_path,
                captured_at=_captured_at_iso(sf),
                backed_up_at=_now_iso(),
                status="ok",
            )
            manifest._con.commit()
            return _ok(sf, "duplicate", dest_path, content_hash, attempts, events)

        # Choose a non-clobbering destination name. If a same-hash file already
        # sits at a candidate name, adopt it (decision 2).
        dest_rel, outcome = _choose_dest(
            backup_root, device_folder, sf, content_hash
        )
        dest_abs = backup_root.backup_dir / dest_rel
        dest_abs.parent.mkdir(parents=True, exist_ok=True)

        if outcome == "adopted":
            # The bytes are already in place; drop our partial.
            _cleanup(partial)
        else:
            # Move into place. We guaranteed above that dest_abs does not
            # exist, so this never overwrites (os.rename on Windows raises if
            # the target exists, which is the safety we want).
            os.rename(partial, dest_abs)
            _fire_fault("after_rename")

        manifest.upsert_file(
            device_id=device_id,
            source_path=sf.path,
            source_size=sf.size,
            source_mtime=int(sf.mtime),
            content_hash=content_hash,
            dest_path=dest_rel,
            captured_at=_captured_at_iso(sf),
            backed_up_at=_now_iso(),
            status="ok",
        )
        manifest._con.commit()
        return _ok(sf, outcome, dest_rel, content_hash, attempts, events)


def _choose_dest(
    backup_root: BackupRoot,
    device_folder: str,
    sf: SourceFile,
    content_hash: str,
) -> tuple[str, str]:
    """Pick a destination path, returning ``(rel_path, outcome)``.

    Walks ``name``, ``name_2``, ``name_3``... For each candidate:
      - if nothing is there, use it (outcome ``"copied"``);
      - if a file is there whose hash equals *content_hash*, adopt it
        (outcome ``"adopted"``, decision 2) — never write a duplicate;
      - otherwise (same name, different content) move to the next suffix.
    Never overwrites: an occupied, different-content name is skipped.
    """
    first = _planned_dest_path(backup_root, device_folder, sf)
    folder, stem, ext = _split_name(first)
    n = 1
    while True:
        rel = _suffixed(folder, stem, ext, n)
        abs_path = backup_root.backup_dir / rel
        if not abs_path.exists():
            return rel, "copied"
        # Occupied: adopt if same hash, else try the next suffix.
        if abs_path.is_file() and _file_hash(abs_path) == content_hash:
            return rel, "adopted"
        n += 1


def _file_hash(path: Path) -> str:
    hasher = blake3()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


# ---------------------------------------------------------------------------
# Worker pool
# ---------------------------------------------------------------------------


def copy_many(
    *,
    source: PhotoSource,
    source_files: Iterable[SourceFile],
    manifest: Manifest,
    backup_root: BackupRoot,
    device_folder: str,
    workers: int = DEFAULT_WORKERS,
    events: EventCallback | None = None,
    cancel: threading.Event | None = None,
) -> list[CopyResult]:
    """Copy many files with a ``ThreadPoolExecutor`` (default 3 workers).

    A single ``commit_lock`` is shared by every worker so dedup/name/rename/
    commit stay serialised (decision 3). ``cancel`` is an optional
    :class:`threading.Event`: once set, no further files are submitted and the
    already-running copies are allowed to finish. Returns the results of the
    files that were actually attempted.

    The manifest's sqlite connection is only ever touched under ``commit_lock``
    (inside :func:`copy_one`), so a single connection is safe across workers.
    """
    commit_lock = threading.Lock()
    cancel = cancel or threading.Event()
    results: list[CopyResult] = []
    results_lock = threading.Lock()

    def _work(sf: SourceFile) -> None:
        if cancel.is_set():
            return
        result = copy_one(
            source=source,
            source_file=sf,
            manifest=manifest,
            backup_root=backup_root,
            device_folder=device_folder,
            commit_lock=commit_lock,
            events=events,
        )
        with results_lock:
            results.append(result)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = []
        for sf in source_files:
            if cancel.is_set():
                break
            futures.append(pool.submit(_work, sf))
        for fut in futures:
            fut.result()  # re-raise any unexpected worker exception

    return results


# ---------------------------------------------------------------------------
# Result / event helpers
# ---------------------------------------------------------------------------


def _ok(
    sf: SourceFile,
    outcome: str,
    dest_rel: str,
    content_hash: str,
    attempts: int,
    events: EventCallback | None,
) -> CopyResult:
    _emit(
        events,
        FileCopied(
            source_path=sf.path,
            dest_path=dest_rel,
            content_hash=content_hash,
            size=sf.size,
            outcome=outcome,  # type: ignore[arg-type]
        ),
    )
    return CopyResult(
        source_path=sf.path,
        status="ok",
        outcome=outcome,
        dest_path=dest_rel,
        content_hash=content_hash,
        attempts=attempts,
        size=sf.size,
    )


def _fail(
    manifest: Manifest,
    commit_lock: threading.Lock,
    sf: SourceFile,
    device_id: str,
    reason: str,
    attempts: int,
    detail: str,
    events: EventCallback | None,
) -> CopyResult:
    """Record a ``failed`` manifest row (hash/dest/captured NULL, decision 13)."""
    with commit_lock:
        manifest.upsert_file(
            device_id=device_id,
            source_path=sf.path,
            source_size=sf.size,
            source_mtime=int(sf.mtime),
            content_hash=None,
            dest_path=None,
            captured_at=None,
            backed_up_at=_now_iso(),
            status="failed",
        )
        manifest._con.commit()
    _emit(
        events,
        FileFailed(
            source_path=sf.path,
            reason=reason,  # type: ignore[arg-type]
            attempts=attempts,
            detail=detail,
        ),
    )
    return CopyResult(
        source_path=sf.path,
        status="failed",
        reason=reason,
        attempts=attempts,
        size=sf.size,
    )


def _emit(events: EventCallback | None, event: object) -> None:
    """Call the events callback, swallowing any error (A8 contract)."""
    if events is None:
        return
    try:
        events(event)
    except Exception:  # noqa: BLE001 - a bad handler must not abort a backup
        log.exception("events callback raised; ignoring")


def _close_quietly(stream: BinaryIO) -> None:
    try:
        stream.close()
    except Exception:  # noqa: BLE001
        pass


def _cleanup(partial: Path) -> None:
    try:
        if partial.exists():
            partial.unlink()
    except OSError:
        pass
