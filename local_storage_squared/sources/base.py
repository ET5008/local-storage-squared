"""
PhotoSource protocol and shared types.

Error hierarchy
---------------
SourceError
  DeviceLocked         – phone screen is locked
  DeviceUntrusted      – phone has not been paired / trusted this PC
  DeviceDisconnected   – USB cable pulled or AFC stream interrupted mid-read
  NoDriver             – Apple Mobile Device service not installed
  ShortRead            – stream ended before source_size bytes were delivered
  ConnectionFailed     – could not reach the AFC service at all

Decision 4: ConnectionFailed is the ONLY error that triggers an automatic
fallback to WpdSource.  Locked and untrusted phones must NOT trigger WPD
because WPD would have the same access problem; the user must intervene.
"""

from __future__ import annotations

import dataclasses
from typing import BinaryIO, Iterator, Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# Value type
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class SourceFile:
    """Metadata for one file on the source device (read-only snapshot)."""

    path: str
    size: int
    mtime: float


# ---------------------------------------------------------------------------
# Error hierarchy
# ---------------------------------------------------------------------------


class SourceError(Exception):
    """Base class for all photo-source errors."""


class DeviceLocked(SourceError):
    """The phone's screen is locked; the user must unlock it."""


class DeviceUntrusted(SourceError):
    """The phone has not approved this computer; the user must tap Trust."""


class DeviceDisconnected(SourceError):
    """The USB cable was pulled or the AFC stream was interrupted mid-read."""


class NoDriver(SourceError):
    """
    The Apple Mobile Device service is not installed.
    The user should install the Apple Devices app or iTunes.
    """


class ShortRead(SourceError):
    """The stream ended before source_size bytes were delivered."""


class ConnectionFailed(SourceError):
    """
    Could not connect to the AFC service at all (service not running,
    usbmux failure, etc.).

    Decision 4: this is the ONLY SourceError subclass that triggers an
    automatic fallback to WpdSource.  All other errors (locked, untrusted,
    disconnected mid-stream) must NOT trigger WPD because WPD would face the
    same access problem or the user must actively intervene first.
    """


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class PhotoSource(Protocol):
    """
    Read-only view of a photo library on a connected device.

    Implementations must never write to, delete from, or rename files on
    the device (feature 9 / spec hard rule 1).
    """

    def device_id(self) -> str:
        """Return the device's unique identifier (e.g. UDID)."""
        ...

    def device_name(self) -> str:
        """Return the human-readable device name (e.g. 'Alice's iPhone')."""
        ...

    def list_files(self) -> Iterator[SourceFile]:
        """
        Yield every file in the camera roll (DCIM tree).

        Raises:
            DeviceLocked: phone screen locked.
            DeviceUntrusted: phone not paired.
            DeviceDisconnected: cable pulled mid-listing.
            ConnectionFailed: could not reach the service.
        """
        ...

    def open(self, path: str) -> BinaryIO:
        """
        Return a binary readable stream for the file at *path*.

        The caller is responsible for closing the returned object.

        Raises:
            DeviceLocked: phone locked during open.
            DeviceDisconnected: cable pulled before or during open.
            ConnectionFailed: could not reach the service.
        """
        ...

    def close(self) -> None:
        """
        Release the connection and all underlying resources.

        Idempotent: calling close() multiple times must not raise.
        """
        ...
