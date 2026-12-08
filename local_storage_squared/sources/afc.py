"""
AfcSource: read an iPhone's DCIM tree over the pymobiledevice3 AFC service.

Design
------
pymobiledevice3's connect/listing API is async (``usbmux.list_devices``,
``create_using_usbmux``, and the ``AfcService`` coroutines).  The rest of the
app (the copier, planner, CLI) is plain synchronous code that expects the
``PhotoSource`` protocol from ``sources/base.py``.  To bridge the two,
``AfcSource`` runs a single asyncio event loop on a daemon background thread
and marshals every coroutine onto it with
``asyncio.run_coroutine_threadsafe``.  ``close()`` stops the loop and joins the
thread.

Read-only
---------
This module only ever calls read-only AFC operations (``stat``, ``listdir``,
``fopen`` in read mode, ``fread``, ``fclose``) and only imports the ``afc``,
``lockdown`` and ``usbmux`` pymobiledevice3 services, so it passes the
phone-safety AST test (feature 9 / task A1).

Deferred imports
----------------
pymobiledevice3 is a real runtime dependency, but it is imported lazily inside
functions so that (a) the unit tests, which inject fakes, never touch the real
package, and (b) the module still imports cleanly on a machine where the
package happens to be missing.

Error mapping (task A7)
-----------------------
locked / password-protected   -> DeviceLocked
pairing / trust               -> DeviceUntrusted
no device / usbmux failure    -> ConnectionFailed
mid-stream drop               -> DeviceDisconnected
Apple Mobile Device service absent -> NoDriver
"""

from __future__ import annotations

import asyncio
import inspect
import io
import posixpath
import subprocess
import threading
from concurrent.futures import Future
from datetime import datetime
from types import SimpleNamespace
from typing import Awaitable, BinaryIO, Callable, Iterator, TypeVar

from local_storage_squared.sources.base import (
    ConnectionFailed,
    DeviceDisconnected,
    DeviceLocked,
    DeviceUntrusted,
    NoDriver,
    SourceError,
    SourceFile,
)

T = TypeVar("T")

_DCIM_ROOT = "/DCIM"
_WALK_CONCURRENCY = 16
_READ_CHUNK = 4 * 1024 * 1024  # 4 MB, matching the copier's read size
# Upper bound on any single coroutine marshalled onto the loop thread. A 4 MB
# AFC read / listdir / connect should finish in well under a minute; the cap
# exists only so a stopped or wedged loop can never block a caller forever.
_LOOP_CALL_TIMEOUT = 300.0
_APPLE_SERVICE = "Apple Mobile Device Service"  # Windows service name

_DRIVER_HELP = (
    "Apple's device service isn't running. Install 'Apple Devices' from the "
    "Microsoft Store (or iTunes), open it once, reconnect the phone and try again."
)


# ---------------------------------------------------------------------------
# Sync/async tolerance
# ---------------------------------------------------------------------------


async def _maybe(value):
    """
    Await *value* if it is awaitable, otherwise return it unchanged.

    pymobiledevice3's AFC / usbmux / lockdown surface is not uniformly async.
    In the pinned release (11.67.2) ``AfcService.stat`` returns a dict,
    ``listdir`` a list and ``fopen`` an int synchronously, while ``fread`` /
    ``fclose`` and the usbmux / lockdown connect calls are coroutines.  Other
    releases differ.  Wrapping every call in ``_maybe`` lets this facade drive
    whichever shape a given version exposes: a coroutine is awaited, a plain
    value is passed straight through.
    """
    if inspect.isawaitable(value):
        return await value
    return value


# ---------------------------------------------------------------------------
# Deferred pymobiledevice3 access
# ---------------------------------------------------------------------------


def _load_pmd3_errors() -> SimpleNamespace:
    """
    Return the pymobiledevice3 exception classes used for mapping.

    Imported lazily so the module loads without the package installed and so
    tests can build the same exception objects the mapper expects.
    """
    from pymobiledevice3 import exceptions as e  # deferred

    return SimpleNamespace(
        PyMobileDevice3Exception=e.PyMobileDevice3Exception,
        # connection / usbmux failures
        ConnectionFailedToUsbmuxdError=e.ConnectionFailedToUsbmuxdError,
        ConnectionFailedError=e.ConnectionFailedError,
        MuxException=e.MuxException,
        NoDeviceConnectedError=e.NoDeviceConnectedError,
        DeviceNotFoundError=e.DeviceNotFoundError,
        # locked
        PasswordRequiredError=e.PasswordRequiredError,
        PasscodeRequiredError=e.PasscodeRequiredError,
        # pairing / trust
        PairingDialogResponsePendingError=e.PairingDialogResponsePendingError,
        UserDeniedPairingError=e.UserDeniedPairingError,
        NotTrustedError=e.NotTrustedError,
        NotPairedError=e.NotPairedError,
        PairingError=e.PairingError,
        # mid-stream drop
        ConnectionTerminatedError=e.ConnectionTerminatedError,
        StreamClosedError=e.StreamClosedError,
    )


async def _default_connect():
    """
    Connect to the single USB iPhone and return its lockdown client.

    Raises the raw pymobiledevice3 exceptions; the caller maps them.
    """
    from pymobiledevice3 import usbmux  # deferred
    from pymobiledevice3.lockdown import create_using_usbmux  # deferred

    devices = await _maybe(usbmux.list_devices())
    usb = [d for d in devices if d.connection_type == "USB"]
    if not usb:
        from pymobiledevice3 import exceptions as e

        raise e.NoDeviceConnectedError("No iPhone found over USB.")
    if len(usb) > 1:
        raise ConnectionFailed(
            "More than one iOS device is connected. Leave only one plugged in."
        )
    return await _maybe(create_using_usbmux(serial=usb[0].serial, pair_timeout=60))


def _default_make_afc(lockdown):
    """Create an AfcService for the given lockdown client."""
    from pymobiledevice3.services.afc import AfcService  # deferred

    return AfcService(lockdown)


def _default_service_present() -> bool:
    """
    Return True if the Apple Mobile Device service appears to be present.

    On Windows this queries the service controller; anywhere else (or if the
    query itself fails to run) we assume present and let the connection attempt
    surface the real problem.  Kept behind a seam so tests can force either
    outcome.
    """
    try:
        result = subprocess.run(
            ["sc", "query", _APPLE_SERVICE],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        # `sc` not available (e.g. non-Windows CI): don't block on detection.
        return True
    # `sc query` returns exit code 1060 when the service does not exist.
    return result.returncode == 0


# ---------------------------------------------------------------------------
# Background-thread event loop
# ---------------------------------------------------------------------------


class _LoopThread:
    """Own a private asyncio event loop running on a daemon thread."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run, name="afc-loop", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    @property
    def thread(self) -> threading.Thread:
        return self._thread

    @property
    def running(self) -> bool:
        """True while the loop thread is alive and able to run coroutines."""
        return self._thread.is_alive() and not self._loop.is_closed()

    def submit(self, coro: Awaitable[T]) -> Future:
        """Schedule *coro* on the loop and return a concurrent.futures.Future."""
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def run(self, coro: Awaitable[T]) -> T:
        """
        Run *coro* to completion on the loop thread and return its result.

        Guards against a stopped loop: scheduling a coroutine on a loop whose
        thread has already been stopped yields a future that never resolves, so
        ``.result()`` would block forever.  We refuse up front if the loop is
        not running, and otherwise bound the wait so a dead loop can never hang
        the caller indefinitely.
        """
        if not self.running:
            # Close the coroutine object so it doesn't leak / warn.
            if inspect.iscoroutine(coro):
                coro.close()
            raise ConnectionFailed("AFC loop is not running (stream used after close).")
        return self.submit(coro).result(timeout=_LOOP_CALL_TIMEOUT)

    def stop(self) -> None:
        if not self._thread.is_alive():
            return
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=10)
        # Close the loop from this thread once it has stopped running.
        if not self._loop.is_running():
            self._loop.close()


# ---------------------------------------------------------------------------
# AfcSource
# ---------------------------------------------------------------------------


class AfcSource:
    """
    Synchronous, read-only ``PhotoSource`` backed by pymobiledevice3 AFC.

    The optional underscore-prefixed arguments are injection seams for tests;
    production code constructs ``AfcSource()`` with no arguments.
    """

    def __init__(
        self,
        *,
        _connect: Callable[[], Awaitable] | None = None,
        _make_afc: Callable[[object], object] | None = None,
        _service_present: Callable[[], bool] | None = None,
    ) -> None:
        self._connect = _connect or _default_connect
        self._make_afc = _make_afc or _default_make_afc
        self._service_present = _service_present or _default_service_present

        self._loop_thread = _LoopThread()
        self._lock = threading.Lock()
        self._lockdown = None  # cached lockdown client
        self._closed = False

    # -- test/introspection helper ------------------------------------------

    @property
    def _thread(self) -> threading.Thread:
        return self._loop_thread.thread

    # -- lifecycle -----------------------------------------------------------

    def _ensure_connected(self):
        """Connect (once) and return the lockdown client, mapping errors."""
        with self._lock:
            if self._closed:
                raise ConnectionFailed("AfcSource is closed.")
            if self._lockdown is not None:
                return self._lockdown

            if not self._service_present():
                raise NoDriver(_DRIVER_HELP)

            try:
                self._lockdown = self._loop_thread.run(self._connect())
            except SourceError:
                raise
            except BaseException as exc:  # pmd3 or usbmux failure
                raise _map_error(exc) from exc
            return self._lockdown

    def close(self) -> None:
        """Release the connection and stop the loop thread. Idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            lockdown = self._lockdown
            self._lockdown = None

        if lockdown is not None:
            close = getattr(lockdown, "close", None)
            if close is not None:
                try:
                    result = close()
                    if inspect.isawaitable(result):
                        self._loop_thread.submit(result).result(timeout=10)
                except BaseException:
                    pass  # best-effort teardown; never raise from close()

        self._loop_thread.stop()

    # -- PhotoSource ---------------------------------------------------------

    def device_id(self) -> str:
        lockdown = self._ensure_connected()
        return str(lockdown.udid)

    def device_name(self) -> str:
        lockdown = self._ensure_connected()
        return str(lockdown.all_values.get("DeviceName", "(unknown)"))

    def list_files(self) -> Iterator[SourceFile]:
        lockdown = self._ensure_connected()
        try:
            items = self._loop_thread.run(self._walk(lockdown))
        except SourceError:
            raise
        except BaseException as exc:
            raise _map_error(exc) from exc
        yield from items

    def open(self, path: str) -> BinaryIO:
        lockdown = self._ensure_connected()
        return _AfcReadStream(self._loop_thread, self._make_afc, lockdown, path)

    # -- async worker --------------------------------------------------------

    async def _walk(self, lockdown) -> list[SourceFile]:
        """Walk ``/DCIM`` with bounded concurrency, returning sorted files."""
        afc = self._make_afc(lockdown)

        # AfcService is not uniformly an async context manager across
        # pymobiledevice3 releases; enter/exit tolerantly via _maybe so the
        # walk works whether the dunders are coroutines, plain callables, or
        # absent entirely.
        enter = getattr(afc, "__aenter__", None)
        exit_ = getattr(afc, "__aexit__", None)
        if enter is not None:
            await _maybe(enter())
        try:
            limit = asyncio.Semaphore(_WALK_CONCURRENCY)
            items: list[SourceFile] = []

            async def entry(path: str) -> None:
                async with limit:
                    info = await _maybe(afc.stat(path))
                if info["st_ifmt"] == "S_IFDIR":
                    await folder(path)
                elif info["st_ifmt"] == "S_IFREG":
                    items.append(
                        SourceFile(
                            path=path,
                            size=int(info["st_size"]),
                            mtime=_mtime_seconds(info["st_mtime"]),
                        )
                    )

            async def folder(path: str) -> None:
                async with limit:
                    names = await _maybe(afc.listdir(path))
                # Batch so a huge folder doesn't spawn thousands of tasks at once.
                for start in range(0, len(names), 256):
                    async with asyncio.TaskGroup() as group:
                        for name in names[start : start + 256]:
                            group.create_task(entry(posixpath.join(path, name)))

            await folder(_DCIM_ROOT)
        finally:
            if exit_ is not None:
                await _maybe(exit_(None, None, None))

        return sorted(items, key=lambda f: f.path)


# ---------------------------------------------------------------------------
# Streaming read adapter
# ---------------------------------------------------------------------------


class _AfcReadStream(io.RawIOBase):
    """
    A read-only, chunk-streaming BinaryIO over a single AFC file handle.

    Bytes are pulled from the device on demand via ``afc.fread`` on the loop
    thread, so a large file never has to be buffered whole in memory.  Any
    pymobiledevice3 error mid-stream is mapped to a ``SourceError`` (usually
    ``DeviceDisconnected``).
    """

    def __init__(self, loop_thread: _LoopThread, make_afc, lockdown, path: str) -> None:
        super().__init__()
        self._loop_thread = loop_thread
        self._path = path
        self._buffer = b""
        self._pos = 0  # read offset within _buffer
        self._eof = False

        try:
            self._afc = make_afc(lockdown)
            self._loop_thread.run(self._aopen())
        except SourceError:
            raise
        except BaseException as exc:
            raise _map_error(exc) from exc

    async def _aopen(self) -> None:
        enter = getattr(self._afc, "__aenter__", None)
        if enter is not None:
            await _maybe(enter())
        self._handle = await _maybe(self._afc.fopen(self._path, "r"))

    async def _aread(self, size: int) -> bytes:
        return await _maybe(self._afc.fread(self._handle, size))

    async def _aclose(self) -> None:
        try:
            await _maybe(self._afc.fclose(self._handle))
        finally:
            exit_ = getattr(self._afc, "__aexit__", None)
            if exit_ is not None:
                await _maybe(exit_(None, None, None))

    # -- RawIOBase ----------------------------------------------------------

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:  # type: ignore[override]
        if self.closed:
            raise ValueError("I/O operation on closed stream")
        if self._pos >= len(self._buffer):
            if self._eof:
                return 0
            self._fill()
            if self._pos >= len(self._buffer):
                return 0
        n = min(len(b), len(self._buffer) - self._pos)
        b[:n] = self._buffer[self._pos : self._pos + n]
        self._pos += n
        return n

    def _fill(self) -> None:
        """Pull the next chunk from the device into the buffer."""
        try:
            chunk = self._loop_thread.run(self._aread(_READ_CHUNK))
        except SourceError:
            raise
        except BaseException as exc:
            raise _map_error(exc) from exc
        if not chunk:
            self._eof = True
            return
        self._buffer = chunk
        self._pos = 0

    def close(self) -> None:  # type: ignore[override]
        if self.closed:
            return
        try:
            self._loop_thread.run(self._aclose())
        except BaseException:
            pass  # best-effort; never raise from close()
        finally:
            super().close()


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


def _map_error(exc: BaseException) -> SourceError:
    """Translate a pymobiledevice3 / usbmux exception into a SourceError."""
    try:
        errs = _load_pmd3_errors()
    except BaseException:
        # pymobiledevice3 missing entirely: treat any failure as a connection
        # problem so the caller can decide whether to fall back.
        return ConnectionFailed(str(exc) or exc.__class__.__name__)

    # Order matters: check the most specific classes first.

    # Locked / passcode-protected phone.
    if isinstance(exc, (errs.PasswordRequiredError, errs.PasscodeRequiredError)):
        return DeviceLocked(
            "The phone is locked. Unlock it, keep it on the home screen and try again."
        )

    # Pairing / trust problems.
    if isinstance(
        exc,
        (
            errs.PairingDialogResponsePendingError,
            errs.UserDeniedPairingError,
            errs.NotTrustedError,
            errs.NotPairedError,
            errs.PairingError,
        ),
    ):
        return DeviceUntrusted(
            "The phone hasn't trusted this computer. Unlock it and tap Trust, "
            "then try again."
        )

    # Stream dropped mid-read / cable pulled.
    if isinstance(exc, (errs.ConnectionTerminatedError, errs.StreamClosedError)):
        return DeviceDisconnected("The connection to the phone dropped mid-read.")

    # usbmux / no-device / generic connection failures.
    if isinstance(
        exc,
        (
            errs.ConnectionFailedToUsbmuxdError,
            errs.ConnectionFailedError,
            errs.MuxException,
            errs.NoDeviceConnectedError,
            errs.DeviceNotFoundError,
        ),
    ):
        return ConnectionFailed(str(exc) or "Could not reach the AFC service.")

    if isinstance(exc, ConnectionRefusedError):
        return ConnectionFailed(_DRIVER_HELP)

    # Anything else from pymobiledevice3: treat as a connection failure so the
    # selector (decision 4) can consider the WPD fallback.
    if isinstance(exc, errs.PyMobileDevice3Exception):
        return ConnectionFailed(str(exc) or exc.__class__.__name__)

    # Non-pmd3 exception: re-raise as a generic connection failure.
    return ConnectionFailed(str(exc) or exc.__class__.__name__)


def _mtime_seconds(value) -> float:
    """Normalise AFC's st_mtime (a datetime) to unix seconds."""
    if isinstance(value, datetime):
        return value.timestamp()
    return float(value)
