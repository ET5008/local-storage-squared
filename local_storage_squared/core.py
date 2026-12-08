"""
core: the backup engine the CLI and the server both call.

``run_backup`` runs spec run-flow steps 1-8 in the M1 shape: **skip-by-key
only**. It loads the device's ``ok`` keys once (``Manifest.ok_keys_for_device``)
and skips any source file whose ``(source_path, size, mtime)`` is already backed
up; everything else goes to the copier, which hashes, verifies and dedups.

The full planner / incremental / missing-file recheck (decision 7) is A10 and
is deliberately NOT implemented here.

``device_info`` returns the name, item count and total size for the ``device``
CLI command and the contract's device payload; it surfaces the A2 source errors
(DeviceLocked / DeviceUntrusted / ...) so the caller can print the fix.

``source_factory`` is a zero-arg callable returning a *fresh* ``PhotoSource``.
Taking a factory (not a live source) keeps the door open for A16's pause/resume
reconnect loop; A8 opens one source for the run and closes it at the end.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from local_storage_squared import copier
from local_storage_squared.drive import BackupRoot
from local_storage_squared.events import (
    EventCallback,
    FileCopied,
    FileFailed,
    Finished,
    Progress,
    StateChanged,
)
from local_storage_squared.manifest import Manifest
from local_storage_squared.report import Report
from local_storage_squared.sources.base import PhotoSource, SourceFile

SourceFactory = Callable[[], PhotoSource]

# Emit at most this many Progress events per second (contract: <= 4/s).
_PROGRESS_INTERVAL = 0.25


@dataclasses.dataclass
class Options:
    """Run options. ``drive`` is the drive root (a letter like ``E:`` or a path)."""

    drive: str
    workers: int = copier.DEFAULT_WORKERS
    source_name: str = "afc"  # recorded in the report (``afc``/``wpd``/``fake``)


# ---------------------------------------------------------------------------
# device_info (feature 1)
# ---------------------------------------------------------------------------


def device_info(source_factory: SourceFactory) -> dict[str, Any]:
    """Return ``{id, name, source, item_count, total_bytes}`` for the device.

    Opens a fresh source, reads its id/name and walks the library to count
    items and sum bytes. Source errors (DeviceLocked, DeviceUntrusted, ...)
    propagate so the CLI/server can show the fix message. The source is always
    closed before returning.
    """
    source = source_factory()
    try:
        device_id = source.device_id()
        name = source.device_name()
        count = 0
        total = 0
        for sf in source.list_files():
            count += 1
            total += sf.size
        return {
            "id": device_id,
            "name": name,
            "source": getattr(source, "source_name", "afc"),
            "item_count": count,
            "total_bytes": total,
        }
    finally:
        _close_quietly(source)


# ---------------------------------------------------------------------------
# run_backup (steps 1-8, M1)
# ---------------------------------------------------------------------------


def run_backup(
    source_factory: SourceFactory,
    drive_root: str,
    options: Options,
    events: EventCallback | None = None,
) -> Report:
    """Run one backup and return its :class:`Report`.

    Steps (spec run-flow, M1 subset):
      1. Open the source; read UDID + name.
      2. Open/create the BackupRoot and manifest; clean stray partials.
      3. Walk the library (path, size, mtime).
      4. Skip-by-key: drop files already backed up ``ok`` for this device.
      6-7. Copy the rest with N workers (hash + verify in the copier).
      8. Write the run row, build the report, write the log.
    """
    emit = _Emitter(events)
    started_dt = datetime.now(timezone.utc)
    t0 = time.monotonic()

    emit.state("preparing")

    # Step 1: source.
    source = source_factory()
    try:
        device_id = source.device_id()
        device_name = source.device_name()

        # Step 2: drive + manifest.
        backup_root = BackupRoot(drive_root)
        backup_root.ensure()
        backup_root.cleanup()  # remove stray .partial / staging leftovers
        manifest = _open_or_create_manifest(backup_root)
        try:
            device_folder = manifest.get_device_folder(device_id, device_name)
            run_id = manifest.start_run(started_at=_iso(started_dt))

            # Step 3: walk.
            all_files = list(source.list_files())

            # Step 4: skip-by-key (M1).
            ok_keys = manifest.ok_keys_for_device(device_id)
            to_copy: list[SourceFile] = []
            skipped = 0
            for sf in all_files:
                key = (sf.path, sf.size, int(sf.mtime))
                if key in ok_keys:
                    skipped += 1
                else:
                    to_copy.append(sf)

            total_files = len(to_copy)
            total_bytes = sum(sf.size for sf in to_copy)

            # Steps 6-7: copy.
            emit.state("copying")
            progress = _ProgressTracker(
                total_files=total_files,
                total_bytes=total_bytes,
                emit=emit,
                t0=t0,
            )
            results = copier.copy_many(
                source=source,
                source_files=to_copy,
                manifest=manifest,
                backup_root=backup_root,
                device_folder=device_folder,
                workers=options.workers,
                events=progress.on_copier_event,
            )

            # Tally outcomes.
            copied = sum(
                1 for r in results if r.status == "ok" and r.outcome == "copied"
            )
            adopted = sum(
                1 for r in results if r.status == "ok" and r.outcome == "adopted"
            )
            duplicates = sum(
                1 for r in results if r.status == "ok" and r.outcome == "duplicate"
            )
            failed_results = [r for r in results if r.status == "failed"]
            copied_bytes = sum(
                r.size for r in results if r.status == "ok" and r.outcome != "duplicate"
            )

            # Step 8: run row + report + log.
            emit.state("finishing")
            ended_dt = datetime.now(timezone.utc)
            manifest.finish_run(
                run_id=run_id,
                ended_at=_iso(ended_dt),
                copied=copied + adopted,
                skipped=skipped + duplicates,
                failed=len(failed_results),
                bytes=copied_bytes,
            )

            report = Report(
                run_id=run_id,
                outcome="completed",
                started_at=_iso(started_dt),
                ended_at=_iso(ended_dt),
                duration_seconds=round(time.monotonic() - t0, 3),
                copied=copied + adopted,
                skipped=skipped,
                duplicates=duplicates,
                failed=len(failed_results),
                bytes=copied_bytes,
                failed_files=[
                    {"path": r.source_path, "reason": _fail_reason_text(r)}
                    for r in failed_results
                ],
                stop_reason=None,
                remaining_count=0,
                remaining_bytes=0,
                warnings=[],
                log_path=None,
                source=options.source_name,
            )
            report.write_log(backup_root)
        finally:
            _close_manifest(manifest)
    finally:
        _close_quietly(source)

    emit.state("done")
    emit.raw(Finished(report=report.to_dict()))
    return report


# ---------------------------------------------------------------------------
# Progress tracking
# ---------------------------------------------------------------------------


class _ProgressTracker:
    """Translates copier FileCopied/FileFailed events into Progress events.

    The copier emits one terminal event per file from worker threads. This
    tracker accumulates counters under a lock, re-forwards the original event
    (so S1 can send ``file_failed``), and emits a throttled ``Progress`` event
    (at most ~4/s) plus a final Progress when every file is accounted for.
    """

    def __init__(
        self,
        *,
        total_files: int,
        total_bytes: int,
        emit: "_Emitter",
        t0: float,
    ) -> None:
        self._total_files = total_files
        self._total_bytes = total_bytes
        self._emit = emit
        self._t0 = t0
        self._lock = threading.Lock()
        self._done_files = 0
        self._failed_files = 0
        self._done_bytes = 0
        self._last_emit = 0.0

    def on_copier_event(self, event: object) -> None:
        # Re-forward the copier's own event unchanged (S1 maps file_failed).
        self._emit.raw(event)

        with self._lock:
            if isinstance(event, FileCopied):
                self._done_files += 1
                self._done_bytes += event.size
            elif isinstance(event, FileFailed):
                self._done_files += 1
                self._failed_files += 1
            else:
                return

            now = time.monotonic()
            is_last = self._done_files >= self._total_files
            if not is_last and (now - self._last_emit) < _PROGRESS_INTERVAL:
                return
            self._last_emit = now
            progress = self._snapshot(now)

        self._emit.raw(progress)

    def _snapshot(self, now: float) -> Progress:
        elapsed = max(now - self._t0, 1e-6)
        bps = int(self._done_bytes / elapsed)
        remaining = max(self._total_bytes - self._done_bytes, 0)
        eta = int(remaining / bps) if bps > 0 else None
        return Progress(
            total_files=self._total_files,
            done_files=self._done_files,
            failed_files=self._failed_files,
            total_bytes=self._total_bytes,
            done_bytes=self._done_bytes,
            bytes_per_sec=bps,
            eta_seconds=eta,
            current_files=[],
        )


# ---------------------------------------------------------------------------
# Emitter helper
# ---------------------------------------------------------------------------


class _Emitter:
    """A thin wrapper that forwards events to the callback, swallowing errors."""

    def __init__(self, callback: EventCallback | None) -> None:
        self._callback = callback

    def raw(self, event: object) -> None:
        if self._callback is None:
            return
        try:
            self._callback(event)
        except Exception:  # noqa: BLE001 - a bad handler must not abort a backup
            pass

    def state(self, state: str) -> None:
        self.raw(StateChanged(state=state))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _fail_reason_text(result: copier.CopyResult) -> str:
    if result.reason == "verify":
        return "hash mismatch after 3 retries"
    if result.reason == "short_read":
        return "short read (file may be an iCloud placeholder)"
    return result.reason or "failed"


def _open_or_create_manifest(backup_root: BackupRoot) -> Manifest:
    if backup_root.manifest_path.exists():
        return Manifest.open(backup_root.manifest_path)
    return Manifest.create(backup_root.manifest_path)


def _close_manifest(manifest: Manifest) -> None:
    try:
        manifest._con.close()
    except Exception:  # noqa: BLE001
        pass


def _close_quietly(source: PhotoSource) -> None:
    try:
        source.close()
    except Exception:  # noqa: BLE001
        pass
