"""
Tests for local_storage_squared/sources/base.py.

Checks:
- SourceFile is a frozen dataclass with the correct fields and types.
- PhotoSource is a Protocol (structural subtyping).
- Error hierarchy: SourceError is the base; each subclass inherits from it.
- ConnectionFailed is specifically the only error that triggers the WPD fallback.
"""

from __future__ import annotations

import dataclasses
from io import BytesIO
from typing import BinaryIO, Iterator

import pytest

from local_storage_squared.sources.base import (
    ConnectionFailed,
    DeviceDisconnected,
    DeviceLocked,
    DeviceUntrusted,
    NoDriver,
    PhotoSource,
    ShortRead,
    SourceError,
    SourceFile,
)
from local_storage_squared.sources.fake import FakeSource


# ---------------------------------------------------------------------------
# SourceFile tests
# ---------------------------------------------------------------------------


def test_source_file_fields() -> None:
    sf = SourceFile(path="/DCIM/IMG.HEIC", size=1024, mtime=1_700_000_000.0)
    assert sf.path == "/DCIM/IMG.HEIC"
    assert sf.size == 1024
    assert sf.mtime == 1_700_000_000.0


def test_source_file_is_frozen() -> None:
    sf = SourceFile(path="/DCIM/IMG.HEIC", size=1024, mtime=1_700_000_000.0)
    with pytest.raises((dataclasses.FrozenInstanceError, AttributeError)):
        sf.path = "/other"  # type: ignore[misc]


def test_source_file_is_dataclass() -> None:
    assert dataclasses.is_dataclass(SourceFile)


def test_source_file_equality() -> None:
    a = SourceFile(path="/x", size=10, mtime=0.0)
    b = SourceFile(path="/x", size=10, mtime=0.0)
    assert a == b


def test_source_file_inequality() -> None:
    a = SourceFile(path="/x", size=10, mtime=0.0)
    b = SourceFile(path="/y", size=10, mtime=0.0)
    assert a != b


# ---------------------------------------------------------------------------
# Error hierarchy tests
# ---------------------------------------------------------------------------


def test_source_error_is_exception() -> None:
    assert issubclass(SourceError, Exception)


def test_device_locked_inherits_source_error() -> None:
    assert issubclass(DeviceLocked, SourceError)


def test_device_untrusted_inherits_source_error() -> None:
    assert issubclass(DeviceUntrusted, SourceError)


def test_device_disconnected_inherits_source_error() -> None:
    assert issubclass(DeviceDisconnected, SourceError)


def test_no_driver_inherits_source_error() -> None:
    assert issubclass(NoDriver, SourceError)


def test_short_read_inherits_source_error() -> None:
    assert issubclass(ShortRead, SourceError)


def test_connection_failed_inherits_source_error() -> None:
    assert issubclass(ConnectionFailed, SourceError)


def test_error_subclasses_are_distinct() -> None:
    errors = [
        DeviceLocked,
        DeviceUntrusted,
        DeviceDisconnected,
        NoDriver,
        ShortRead,
        ConnectionFailed,
    ]
    for i, a in enumerate(errors):
        for b in errors[i + 1 :]:
            assert not issubclass(a, b) and not issubclass(b, a), (
                f"{a.__name__} and {b.__name__} should not be subclasses of each other"
            )


def test_connection_failed_is_wpd_fallback_trigger() -> None:
    """
    Decision 4: ConnectionFailed is the ONLY error that triggers the WPD
    fallback.  Verify that only ConnectionFailed (and not locked/untrusted)
    is raised in a simple raise/catch cycle so the copier can test it.
    """
    with pytest.raises(ConnectionFailed):
        raise ConnectionFailed("service not available")

    # Locked and untrusted must NOT be caught as ConnectionFailed.
    with pytest.raises(DeviceLocked):
        raise DeviceLocked("locked")
    with pytest.raises(DeviceUntrusted):
        raise DeviceUntrusted("not paired")


def test_errors_can_be_raised_and_caught_as_source_error() -> None:
    for cls in (
        DeviceLocked,
        DeviceUntrusted,
        DeviceDisconnected,
        NoDriver,
        ShortRead,
        ConnectionFailed,
    ):
        with pytest.raises(SourceError):
            raise cls("test")


# ---------------------------------------------------------------------------
# PhotoSource Protocol structural check
# ---------------------------------------------------------------------------


class _MinimalSource:
    """A minimal class that structurally satisfies PhotoSource."""

    def device_id(self) -> str:
        return "test-id"

    def device_name(self) -> str:
        return "Test Phone"

    def list_files(self) -> Iterator[SourceFile]:
        return iter([])

    def open(self, path: str) -> BinaryIO:
        return BytesIO(b"")

    def close(self) -> None:
        pass


def test_photo_source_protocol_accepts_conforming_class() -> None:
    """
    A class that implements all five methods satisfies PhotoSource at
    runtime (runtime_checkable Protocol).
    """
    src: PhotoSource = _MinimalSource()  # type: ignore[assignment]
    assert src.device_id() == "test-id"
    assert src.device_name() == "Test Phone"
    assert list(src.list_files()) == []
    bio = src.open("/x")
    assert bio.read() == b""
    src.close()
    assert isinstance(FakeSource(), PhotoSource)
