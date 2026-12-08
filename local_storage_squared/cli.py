"""
Command-line interface for local-storage-squared.

This module is argument parsing + a call into :mod:`local_storage_squared.core`
+ printing the result. It contains **no backup logic** — the core is the engine
the server and the UI call too (design constraint).

Commands
--------
``backup --drive E: [--workers N]``   run a backup and print the feature-8 summary.
``status --drive E:``                 print the last run recorded on that drive.
``device``                            print name, item count, total size and the
                                      elapsed seconds (feature 1); locked/untrusted
                                      phones print a message that names the fix.

``--fake`` (hidden) maps the source to a deterministic ``FakeSource`` built with
``make_library`` so tests and demos need no phone or real drive. With ``--fake``,
``--drive`` may be a filesystem path (a tmp dir), not only a drive letter. The
env var ``LSS_FAKE_DEVICE_STATE`` (``locked`` / ``untrusted``) forces the fake
source to raise the matching A2 error, so the device-fix messages are testable.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Callable

from local_storage_squared import core
from local_storage_squared.sources.base import (
    ConnectionFailed,
    DeviceLocked,
    DeviceUntrusted,
    NoDriver,
    SourceError,
)

# Default fake library (small, deterministic). Mixed extensions, Live Photo
# pairs and a duplicate, via make_library.
_FAKE_LIBRARY_SIZE = 60
_FAKE_LIBRARY_SEED = 1

# Fix messages that name the exact user action (feature 1 / contract device table).
_FIX_MESSAGES = {
    DeviceLocked: "iPhone is locked. Unlock the iPhone and try again.",
    DeviceUntrusted: "This PC isn't trusted yet. Unlock the iPhone and tap Trust.",
    NoDriver: (
        "Apple's device drivers are missing. Install Apple Devices from the "
        "Microsoft Store, then reconnect."
    ),
    ConnectionFailed: (
        "Couldn't reach the iPhone. Plug it in with a data cable and unlock it."
    ),
}


# ---------------------------------------------------------------------------
# Source factories
# ---------------------------------------------------------------------------


def _fake_source_factory() -> Callable[[], object]:
    """Return a zero-arg factory that builds a fresh FakeSource library.

    Honours ``LSS_FAKE_DEVICE_STATE`` so ``device``'s locked/untrusted paths
    are exercisable from a subprocess without a phone.
    """
    from local_storage_squared.sources.fake import FakeSource, make_library

    state = os.environ.get("LSS_FAKE_DEVICE_STATE")
    library = make_library(_FAKE_LIBRARY_SIZE, seed=_FAKE_LIBRARY_SEED)

    def factory() -> object:
        src = FakeSource()
        for lf in library:
            src.add_file(lf.path, lf._content, mtime=lf.mtime)
        if state == "locked":
            _wrap_error(src, DeviceLocked("locked"))
        elif state == "untrusted":
            _wrap_error(src, DeviceUntrusted("untrusted"))
        return src

    return factory


def _wrap_error(src: object, exc: SourceError) -> None:
    """Make a FakeSource raise *exc* from device_name/list_files (test seam)."""

    def _raise(*_a, **_k):
        raise exc

    src.device_name = _raise  # type: ignore[attr-defined]
    src.list_files = _raise  # type: ignore[attr-defined]


def _real_source_factory() -> Callable[[], object]:
    """Return a factory that builds a fresh AfcSource (the real phone path)."""
    from local_storage_squared.sources.afc import AfcSource

    return lambda: AfcSource()


def _source_factory(fake: bool) -> Callable[[], object]:
    return _fake_source_factory() if fake else _real_source_factory()


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _cmd_backup(args: argparse.Namespace) -> int:
    factory = _source_factory(args.fake)
    options = core.Options(
        drive=args.drive,
        workers=args.workers,
        source_name="fake" if args.fake else "afc",
    )
    try:
        report = core.run_backup(factory, args.drive, options, events=None)
    except SourceError as exc:
        _print_fix(exc)
        return 2
    print(report.summary())
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    from local_storage_squared.drive import BackupRoot
    from local_storage_squared.manifest import Manifest

    root = BackupRoot(args.drive)
    if not root.manifest_path.exists():
        print(f"No backup found on {args.drive} (no manifest yet).")
        return 0
    manifest = Manifest.open(root.manifest_path)
    try:
        last = manifest.last_run()
    finally:
        manifest._con.close()
    if last is None:
        print(f"No completed run on {args.drive} yet.")
        return 0
    print(f"Last run on {args.drive}:")
    print(f"  started:  {last['started_at']}")
    print(f"  ended:    {last['ended_at']}")
    print(f"  copied:   {last['copied']}")
    print(f"  skipped:  {last['skipped']}")
    print(f"  failed:   {last['failed']}")
    print(f"  bytes:    {last['bytes']}")
    return 0


def _cmd_device(args: argparse.Namespace) -> int:
    factory = _source_factory(args.fake)
    start = time.monotonic()  # feature 1: the 10 s timer starts here.
    try:
        info = core.device_info(factory)
    except SourceError as exc:
        elapsed = time.monotonic() - start
        _print_fix(exc)
        print(f"Elapsed: {elapsed:.1f} s", file=sys.stderr)
        return 2
    elapsed = time.monotonic() - start
    print(f"Device:     {info['name']}")
    print(f"Source:     {info['source']}")
    print(f"Item count: {info['item_count']}")
    print(f"Total size: {info['total_bytes']} bytes")
    print(f"Elapsed:    {elapsed:.1f} s")
    return 0


def _print_fix(exc: SourceError) -> None:
    message = _FIX_MESSAGES.get(type(exc))
    if message is None:
        # Fall back to the base-class mapping, else the exception text.
        for cls, msg in _FIX_MESSAGES.items():
            if isinstance(exc, cls):
                message = msg
                break
    print(message or str(exc), file=sys.stderr)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-storage-squared",
        description="Back up iPhone photos and videos to a USB drive, verified by hash.",
    )
    subparsers = parser.add_subparsers(dest="command")

    backup = subparsers.add_parser(
        "backup", help="Copy new photos from the phone to the drive."
    )
    backup.add_argument(
        "--drive", required=True, metavar="DRIVE", help="Drive letter or path, e.g. E:"
    )
    backup.add_argument(
        "--workers",
        type=int,
        default=core.copier.DEFAULT_WORKERS,
        metavar="N",
        help="Parallel copy workers (default: 3)",
    )
    backup.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    backup.set_defaults(func=_cmd_backup)

    status = subparsers.add_parser("status", help="Show backup status for a drive.")
    status.add_argument(
        "--drive", required=True, metavar="DRIVE", help="Drive letter or path, e.g. E:"
    )
    status.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    status.set_defaults(func=_cmd_status)

    device = subparsers.add_parser(
        "device", help="Print connected device name, item count and total size."
    )
    device.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    device.set_defaults(func=_cmd_device)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point. Returns a process exit code (0 on success).

    ``console_scripts`` uses the return value as the exit status, and
    ``python -m local_storage_squared.cli`` passes it to ``sys.exit`` below.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
