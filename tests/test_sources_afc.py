"""
Tests for local_storage_squared/sources/afc.py (task A7).

The real pymobiledevice3 classes are never used here: every usbmux /
lockdown / AFC interaction is replaced by a fake that the AfcSource drives
through its background-thread asyncio loop.  This keeps the suite green on a
machine with no phone (and, thanks to deferred imports, even one without the
pymobiledevice3 package).

Test groups
-----------
Error mapping (via the connect path):
  test_connect_no_usbmux_maps_to_connection_failed
  test_connect_no_device_maps_to_connection_failed
  test_connect_locked_maps_to_device_locked
  test_connect_password_required_maps_to_device_locked
  test_connect_pairing_pending_maps_to_device_untrusted
  test_connect_user_denied_maps_to_device_untrusted
  test_connect_not_trusted_maps_to_device_untrusted

Driver detection:
  test_missing_apple_service_maps_to_no_driver
  test_present_apple_service_does_not_raise

Protocol behaviour (with a fully fake backend):
  test_device_id_and_name
  test_list_files_walks_dcim
  test_open_streams_bytes_chunked
  test_open_short_read_reports_actual_bytes
  test_mid_stream_drop_maps_to_device_disconnected
  test_close_is_idempotent_and_tears_down_thread

Hardware smoke test:
  test_hardware_smoke  (marked hardware, skipped by default)
"""

from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest

from local_storage_squared.sources import afc as afc_mod
from local_storage_squared.sources.afc import AfcSource
from local_storage_squared.sources.base import (
    ConnectionFailed,
    DeviceDisconnected,
    DeviceLocked,
    DeviceUntrusted,
    NoDriver,
    PhotoSource,
    SourceFile,
)


# ---------------------------------------------------------------------------
# Fakes that stand in for the pymobiledevice3 surface the module touches.
# ---------------------------------------------------------------------------


class _FakeStat:
    """Mimic the dict returned by AfcService.stat()."""


def _dir_stat():
    return {"st_ifmt": "S_IFDIR"}


def _file_stat(size: int, mtime_epoch: int):
    return {
        "st_ifmt": "S_IFREG",
        "st_size": size,
        "st_mtime": datetime.fromtimestamp(mtime_epoch, tz=timezone.utc),
    }


class FakeAfc:
    """
    Stand-in for pymobiledevice3's AfcService that faithfully mirrors the
    SYNC/ASYNC split of the pinned release (11.67.2):

      * ``stat`` -> dict, ``listdir`` -> list[str], ``fopen`` -> int   (SYNC)
      * ``fread`` / ``fclose``                                         (ASYNC)

    Making these methods plain (non-coroutine) is deliberate: it encodes the
    real contract, so an unconditional ``await afc.stat(...)`` in the facade
    would raise ``TypeError`` here rather than silently passing.  The facade
    tolerates both shapes via ``_maybe``; see ``FakeAsyncAfc`` for the all-async
    variant.

    tree: path -> list[child names]   (a folder)
    files: path -> bytes              (a regular file)
    """

    def __init__(self, tree: dict[str, list[str]], files: dict[str, bytes],
                 mtimes: dict[str, int] | None = None,
                 drop_after: int | None = None) -> None:
        self.tree = tree
        self.files = files
        self.mtimes = mtimes or {}
        self.drop_after = drop_after  # raise mid-stream after N bytes read
        self._served = 0
        self._handles: dict[int, dict] = {}
        self._next_handle = 1
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False

    # -- SYNC methods (match real AfcService 11.67.2) -----------------------

    def stat(self, path: str):
        if path in self.tree:
            return _dir_stat()
        if path in self.files:
            return _file_stat(len(self.files[path]), self.mtimes.get(path, 1_700_000_000))
        raise KeyError(path)

    def listdir(self, path: str):
        return list(self.tree[path])

    def fopen(self, path: str, mode: str) -> int:
        assert mode == "r", f"AFC opened with non-read mode {mode!r}"
        handle = self._next_handle
        self._next_handle += 1
        self._handles[handle] = {"path": path, "pos": 0}
        return handle

    # -- ASYNC methods (match real AfcService 11.67.2) ----------------------

    async def fread(self, handle, size: int) -> bytes:
        state = self._handles[handle]
        data = self.files[state["path"]]
        pos = state["pos"]
        chunk = data[pos:pos + size]
        state["pos"] = pos + len(chunk)
        self._served += len(chunk)
        if self.drop_after is not None and self._served > self.drop_after:
            raise _errs().ConnectionTerminatedError("cable pulled")
        return chunk

    async def fclose(self, handle):
        return None


class FakeAsyncAfc(FakeAfc):
    """
    All-async variant: every AFC method is a coroutine.

    Some pymobiledevice3 versions may expose ``stat`` / ``listdir`` / ``fopen``
    as coroutines.  The facade must work against this shape too (``_maybe``
    awaits a coroutine, returns a plain value unchanged), so this fake exists to
    prove the async path keeps working.
    """

    async def stat(self, path: str):  # type: ignore[override]
        return FakeAfc.stat(self, path)

    async def listdir(self, path: str):  # type: ignore[override]
        return FakeAfc.listdir(self, path)

    async def fopen(self, path: str, mode: str):  # type: ignore[override]
        return FakeAfc.fopen(self, path, mode)


class FakeLockdown:
    def __init__(self, name="Test iPhone", udid="UDID-TEST-0001"):
        self.all_values = {"DeviceName": name}
        self.udid = udid
        self.product_version = "17.0"
        self.product_type = "iPhone15,2"
        self.closed = False

    async def close(self):
        self.closed = True


def _errs():
    """Return a namespace of the pmd3 exception classes the module maps."""
    return afc_mod._load_pmd3_errors()


# ---------------------------------------------------------------------------
# Helpers to build an AfcSource whose backend is the fakes above.
# ---------------------------------------------------------------------------


def make_source(
    *,
    afc: FakeAfc | None = None,
    lockdown: FakeLockdown | None = None,
    connect_error: Exception | None = None,
    service_present: bool = True,
) -> AfcSource:
    """Build an AfcSource wired to fakes via its injectable seams."""
    lockdown = lockdown or FakeLockdown()
    afc = afc or FakeAfc({"/DCIM": []}, {})

    async def fake_connect():
        if connect_error is not None:
            raise connect_error
        return lockdown

    def fake_make_afc(_lockdown):
        return afc

    return AfcSource(
        _connect=fake_connect,
        _make_afc=fake_make_afc,
        _service_present=lambda: service_present,
    )


# a tiny DCIM tree reused by several tests
def sample_backend(drop_after: int | None = None, cls: type[FakeAfc] = FakeAfc) -> FakeAfc:
    tree = {
        "/DCIM": ["100APPLE", "readme.txt"],
        "/DCIM/100APPLE": ["IMG_0001.HEIC", "IMG_0001.MOV"],
    }
    files = {
        "/DCIM/readme.txt": b"hello",
        "/DCIM/100APPLE/IMG_0001.HEIC": b"A" * 10_000,
        "/DCIM/100APPLE/IMG_0001.MOV": b"B" * 5_000,
    }
    mtimes = {
        "/DCIM/readme.txt": 1_700_000_001,
        "/DCIM/100APPLE/IMG_0001.HEIC": 1_700_000_002,
        "/DCIM/100APPLE/IMG_0001.MOV": 1_700_000_003,
    }
    return cls(tree, files, mtimes, drop_after=drop_after)


# ---------------------------------------------------------------------------
# Error mapping on connect
# ---------------------------------------------------------------------------


def test_connect_no_usbmux_maps_to_connection_failed():
    err = _errs().ConnectionFailedToUsbmuxdError("usbmuxd down")
    src = make_source(connect_error=err)
    with pytest.raises(ConnectionFailed):
        src.device_name()
    src.close()


def test_connect_no_device_maps_to_connection_failed():
    err = _errs().NoDeviceConnectedError("no device")
    src = make_source(connect_error=err)
    with pytest.raises(ConnectionFailed):
        src.device_name()
    src.close()


def test_connect_locked_maps_to_device_locked():
    err = _errs().PasscodeRequiredError("locked", "id", "17.0")
    src = make_source(connect_error=err)
    with pytest.raises(DeviceLocked):
        src.device_name()
    src.close()


def test_connect_password_required_maps_to_device_locked():
    err = _errs().PasswordRequiredError("password required")
    src = make_source(connect_error=err)
    with pytest.raises(DeviceLocked):
        src.device_name()
    src.close()


def test_connect_pairing_pending_maps_to_device_untrusted():
    err = _errs().PairingDialogResponsePendingError("tap trust")
    src = make_source(connect_error=err)
    with pytest.raises(DeviceUntrusted):
        src.device_name()
    src.close()


def test_connect_user_denied_maps_to_device_untrusted():
    err = _errs().UserDeniedPairingError("don't trust")
    src = make_source(connect_error=err)
    with pytest.raises(DeviceUntrusted):
        src.device_name()
    src.close()


def test_connect_not_trusted_maps_to_device_untrusted():
    err = _errs().NotTrustedError("not trusted")
    src = make_source(connect_error=err)
    with pytest.raises(DeviceUntrusted):
        src.device_name()
    src.close()


# ---------------------------------------------------------------------------
# Driver detection
# ---------------------------------------------------------------------------


def test_missing_apple_service_maps_to_no_driver():
    src = make_source(service_present=False)
    with pytest.raises(NoDriver):
        src.device_name()
    src.close()


def test_present_apple_service_does_not_raise():
    src = make_source(afc=sample_backend())
    assert src.device_name() == "Test iPhone"
    src.close()


# ---------------------------------------------------------------------------
# Protocol behaviour
# ---------------------------------------------------------------------------


def test_is_a_photo_source():
    src = make_source()
    assert isinstance(src, PhotoSource)
    src.close()


def test_device_id_and_name():
    src = make_source(lockdown=FakeLockdown(name="Alice's iPhone", udid="ABC123"))
    assert src.device_id() == "ABC123"
    assert src.device_name() == "Alice's iPhone"
    src.close()


def test_list_files_walks_dcim():
    src = make_source(afc=sample_backend())
    files = list(src.list_files())
    paths = [f.path for f in files]
    assert paths == sorted(paths), "list_files should return a stable sorted order"
    assert "/DCIM/100APPLE/IMG_0001.HEIC" in paths
    assert "/DCIM/100APPLE/IMG_0001.MOV" in paths
    assert "/DCIM/readme.txt" in paths
    heic = next(f for f in files if f.path.endswith("IMG_0001.HEIC"))
    assert isinstance(heic, SourceFile)
    assert heic.size == 10_000
    assert heic.mtime == 1_700_000_002
    src.close()


def test_open_streams_bytes_chunked():
    src = make_source(afc=sample_backend())
    stream = src.open("/DCIM/100APPLE/IMG_0001.HEIC")
    try:
        # Read in small chunks to exercise the streaming adapter.
        first = stream.read(4096)
        assert len(first) == 4096
        rest = stream.read()
        assert len(first) + len(rest) == 10_000
        assert first + rest == b"A" * 10_000
    finally:
        stream.close()
    src.close()


def test_open_returns_binary_io_readall():
    src = make_source(afc=sample_backend())
    stream = src.open("/DCIM/100APPLE/IMG_0001.MOV")
    try:
        assert isinstance(stream, io.IOBase)
        assert stream.read() == b"B" * 5_000
    finally:
        stream.close()
    src.close()


def test_mid_stream_drop_maps_to_device_disconnected():
    # Drop the connection after 6000 bytes of a 10000-byte file.
    src = make_source(afc=sample_backend(drop_after=6000))
    stream = src.open("/DCIM/100APPLE/IMG_0001.HEIC")
    with pytest.raises(DeviceDisconnected):
        stream.read()  # read-all pulls past the drop point
    stream.close()
    src.close()


def test_close_is_idempotent_and_tears_down_thread():
    src = make_source(afc=sample_backend())
    assert src.device_name() == "Test iPhone"
    src.close()
    src.close()  # second close must not raise
    # The background thread should have stopped.
    assert not src._thread.is_alive()


# ---------------------------------------------------------------------------
# Sync vs async method contract (regression for the unconditional-await bug)
# ---------------------------------------------------------------------------


def test_sync_afc_methods_walk_and_stream():
    """
    stat/listdir/fopen are SYNC on the pinned pymobiledevice3 (11.67.2).

    This drives a full list_files() + open()/read() against a fake whose
    stat/listdir/fopen are plain (non-coroutine) methods.  It fails against an
    unconditional ``await afc.stat(...)`` (TypeError: object dict can't be used
    in 'await' expression) and passes once the facade awaits via _maybe.
    """
    backend = sample_backend(cls=FakeAfc)
    # Guard: these really are sync methods on the fake.
    import inspect as _inspect

    assert not _inspect.iscoroutinefunction(backend.stat)
    assert not _inspect.iscoroutinefunction(backend.listdir)
    assert not _inspect.iscoroutinefunction(backend.fopen)
    assert _inspect.iscoroutinefunction(backend.fread)

    src = make_source(afc=backend)
    try:
        files = list(src.list_files())
        paths = [f.path for f in files]
        assert "/DCIM/100APPLE/IMG_0001.HEIC" in paths
        heic = next(f for f in files if f.path.endswith("IMG_0001.HEIC"))
        assert heic.size == 10_000
        assert heic.mtime == 1_700_000_002

        stream = src.open("/DCIM/100APPLE/IMG_0001.HEIC")
        try:
            assert stream.read() == b"A" * 10_000
        finally:
            stream.close()
    finally:
        src.close()


def test_async_afc_methods_also_supported():
    """The facade must also tolerate an all-async AFC surface (via _maybe)."""
    backend = sample_backend(cls=FakeAsyncAfc)
    import inspect as _inspect

    assert _inspect.iscoroutinefunction(backend.stat)
    assert _inspect.iscoroutinefunction(backend.fopen)

    src = make_source(afc=backend)
    try:
        files = list(src.list_files())
        assert any(f.path.endswith("IMG_0001.MOV") for f in files)
        stream = src.open("/DCIM/100APPLE/IMG_0001.MOV")
        try:
            assert stream.read() == b"B" * 5_000
        finally:
            stream.close()
    finally:
        src.close()


def test_read_after_close_raises_not_hangs():
    """
    Reading a stream AFTER AfcSource.close() stopped the loop thread must raise
    promptly rather than block forever on a future that never resolves.

    The closed-flag / not-running check makes this immediate, so the test
    cannot hang the suite.
    """
    src = make_source(afc=sample_backend())
    stream = src.open("/DCIM/100APPLE/IMG_0001.HEIC")
    # Close the source first: this stops the background loop thread.
    src.close()
    assert not src._thread.is_alive()
    # Now attempt to read from the still-open stream; must raise immediately.
    with pytest.raises(ConnectionFailed):
        stream.read()
    stream.close()  # best-effort; must not raise


# ---------------------------------------------------------------------------
# Hardware smoke test (skipped unless -m hardware)
# ---------------------------------------------------------------------------


@pytest.mark.hardware
def test_hardware_smoke():
    """
    Real end-to-end check against a plugged-in, unlocked, trusted iPhone.
    Skipped by default; run with: uv run pytest -m hardware
    """
    src = AfcSource()
    try:
        name = src.device_name()
        udid = src.device_id()
        assert name and udid
        files = list(src.list_files())
        assert files, "expected at least one file in /DCIM"
        first = files[0]
        with src.open(first.path) as stream:
            head = stream.read(4096)
        assert isinstance(head, (bytes, bytearray))
    finally:
        src.close()
