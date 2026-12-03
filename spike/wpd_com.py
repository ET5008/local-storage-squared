"""Read-only Windows Portable Devices access for the M0 spike (throwaway).

Only enumeration, property reads and read streams are used, and the device is
opened with GENERIC_READ.
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta

sys.coinit_flags = 0  # multithreaded COM; must be set before importing comtypes

import comtypes  # noqa: E402
import comtypes.client  # noqa: E402
from comtypes import GUID  # noqa: E402

api = comtypes.client.GetModule("portabledeviceapi.dll")
types = comtypes.client.GetModule("portabledevicetypes.dll")

GENERIC_READ = 0x80000000
STGM_READ = 0
VT_DATE = 7


def _key(fmtid: str, pid: int):
    key = api._tagpropertykey()
    key.fmtid = GUID(fmtid)
    key.pid = pid
    return key


_OBJECT = "{EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C}"
OBJECT_NAME = _key(_OBJECT, 4)
OBJECT_CONTENT_TYPE = _key(_OBJECT, 7)
OBJECT_SIZE = _key(_OBJECT, 11)
OBJECT_ORIGINAL_FILE_NAME = _key(_OBJECT, 12)
OBJECT_DATE_CREATED = _key(_OBJECT, 18)
OBJECT_DATE_MODIFIED = _key(_OBJECT, 19)

_CLIENT = "{204D9F0C-2292-4080-9F42-40664E70F859}"
CLIENT_NAME = _key(_CLIENT, 2)
CLIENT_MAJOR_VERSION = _key(_CLIENT, 3)
CLIENT_MINOR_VERSION = _key(_CLIENT, 4)
CLIENT_REVISION = _key(_CLIENT, 5)
CLIENT_DESIRED_ACCESS = _key(_CLIENT, 9)

RESOURCE_DEFAULT = _key("{E81E79BE-34F0-41BF-B53F-F1A06AE87842}", 0)

CONTENT_TYPE_FOLDER = GUID("{27E2E392-A111-48E0-AB0C-E17705A05F85}")
CONTENT_TYPE_FUNCTIONAL_OBJECT = GUID("{99ED0160-17FF-4C44-9D98-1D7A6F941921}")


class _PropVariantDate(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("date", ctypes.c_double)]


@dataclass(frozen=True)
class WpdFile:
    object_id: str
    path: str  # folder names joined with "/", for reporting
    name: str
    size: int
    mtime: int | None  # unix seconds, reading the device's value as local time


def initialize_thread() -> None:
    comtypes.CoInitializeEx(0)


def uninitialize_thread() -> None:
    comtypes.CoUninitialize()


def ole_date_to_unix(value: float) -> int | None:
    """OLE automation date (days since 1899-12-30, no time zone) to unix seconds."""
    try:
        return int((datetime(1899, 12, 30) + timedelta(days=value)).timestamp())
    except (OverflowError, OSError, ValueError):  # Windows rejects dates around and before 1970
        return None


def list_apple_devices() -> list[tuple[str, str]]:
    """(pnp_id, friendly_name) for each Apple device. USB drives also show up in WPD, so filter."""
    manager = comtypes.client.CreateObject(api.PortableDeviceManager, interface=api.IPortableDeviceManager)
    manager.RefreshDeviceList()
    count = ctypes.c_ulong(0)
    manager._IPortableDeviceManager__com_GetDevices(None, ctypes.byref(count))
    if not count.value:
        return []
    ids = (ctypes.c_wchar_p * count.value)()
    manager._IPortableDeviceManager__com_GetDevices(
        ctypes.cast(ids, ctypes.POINTER(ctypes.c_wchar_p)), ctypes.byref(count)
    )
    devices = []
    for pnp_id in ids[: count.value]:
        if "vid_05ac" not in pnp_id.lower():
            continue
        devices.append((pnp_id, _friendly_name(manager, pnp_id)))
    return devices


def _friendly_name(manager, pnp_id: str) -> str:
    length = ctypes.c_ulong(0)
    try:
        get = manager._IPortableDeviceManager__com_GetDeviceFriendlyName
        get(pnp_id, None, ctypes.byref(length))
        buffer = ctypes.create_unicode_buffer(length.value)
        get(pnp_id, ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ushort)), ctypes.byref(length))
        return buffer.value
    except comtypes.COMError:
        return "(unnamed)"


def client_info():
    values = comtypes.client.CreateObject(types.PortableDeviceValues, interface=api.IPortableDeviceValues)
    values.SetStringValue(CLIENT_NAME, "m0-spike")
    values.SetUnsignedIntegerValue(CLIENT_MAJOR_VERSION, 0)
    values.SetUnsignedIntegerValue(CLIENT_MINOR_VERSION, 1)
    values.SetUnsignedIntegerValue(CLIENT_REVISION, 0)
    values.SetUnsignedIntegerValue(CLIENT_DESIRED_ACCESS, GENERIC_READ)
    return values


def read_stream(stream, buffer) -> int:
    """One IStream read into a ctypes ubyte array. Returns the byte count (0 = end)."""
    got = ctypes.c_ulong(0)
    stream._ISequentialStream__com_RemoteRead(
        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)), len(buffer), ctypes.byref(got)
    )
    return got.value


class WpdDevice:
    """One open handle. Create and use it on a single initialized thread."""

    def __init__(self, pnp_id: str):
        self._device = comtypes.client.CreateObject(api.PortableDeviceFTM, interface=api.IPortableDevice)
        self._device.Open(pnp_id, client_info())
        self._content = self._device.Content()
        self._properties = self._content.Properties()
        self._resources = self._content.Transfer()

    def close(self) -> None:
        self._device.Close()

    def _children(self, parent_id: str):
        enum = self._content.EnumObjects(0, parent_id, None)
        batch = 64
        while True:
            ids = (ctypes.c_wchar_p * batch)()
            fetched = ctypes.c_ulong(0)
            enum._IEnumPortableDeviceObjectIDs__com_Next(
                batch, ctypes.cast(ids, ctypes.POINTER(ctypes.c_wchar_p)), ctypes.byref(fetched)
            )
            if not fetched.value:
                return
            yield from ids[: fetched.value]

    def _values(self, object_id: str):
        # Passing no key collection returns every property.
        return self._properties.GetValues(object_id, None)

    @staticmethod
    def _string(values, key) -> str | None:
        try:
            return values.GetStringValue(key)
        except comtypes.COMError:
            return None

    @staticmethod
    def _date(values, key) -> int | None:
        try:
            variant = values.GetValue(key)
        except comtypes.COMError:
            return None
        date = ctypes.cast(ctypes.byref(variant), ctypes.POINTER(_PropVariantDate)).contents
        return ole_date_to_unix(date.date) if date.vt == VT_DATE else None

    def walk(self, parent_id: str = "DEVICE", prefix: str = ""):
        """Yield every file under parent_id."""
        for object_id in list(self._children(parent_id)):
            values = self._values(object_id)
            name = self._string(values, OBJECT_ORIGINAL_FILE_NAME) or self._string(values, OBJECT_NAME) or object_id
            content_type = values.GetGuidValue(OBJECT_CONTENT_TYPE)
            if content_type in (CONTENT_TYPE_FOLDER, CONTENT_TYPE_FUNCTIONAL_OBJECT):
                yield from self.walk(object_id, f"{prefix}/{name}")
                continue
            try:
                size = int(values.GetUnsignedLargeIntegerValue(OBJECT_SIZE))
            except comtypes.COMError:
                size = 0
            mtime = self._date(values, OBJECT_DATE_MODIFIED) or self._date(values, OBJECT_DATE_CREATED)
            yield WpdFile(object_id, f"{prefix}/{name}", name, size, mtime)

    def read_chunks(self, object_id: str, chunk_size: int = 0):
        """Yield the file's bytes. chunk_size 0 uses the driver's suggested size."""
        optimal, stream = self._resources.GetStream(object_id, RESOURCE_DEFAULT, STGM_READ, ctypes.c_ulong(0))
        buffer = (ctypes.c_ubyte * (chunk_size or optimal or 256 * 1024))()
        view = memoryview(buffer)
        while got := read_stream(stream, buffer):
            yield view[:got]  # only valid until the next iteration
