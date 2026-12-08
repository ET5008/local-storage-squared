"""dates: extract a capture date from EXIF / QuickTime metadata.

``capture_date`` returns a ``(datetime | None, source)`` pair. The ``source``
string names which branch produced the date, so callers (the copier, the
planner) can log or report it. The values are:

    ``"exif"``       photo DateTimeOriginal from EXIF (JPEG/HEIC/...).
    ``"quicktime"``  a QuickTime/MP4 ``moov`` metadata date (video).
    ``"mtime"``      the filesystem modification time (fallback).
    ``None``         no date available -> the caller files it under
                     ``Unknown-date`` (spec drive layout).

The returned ``datetime`` is always naive (no tzinfo). EXIF and the QuickTime
``creationdate`` are local wall-clock times (the ``creationdate`` offset is
dropped, keeping the wall-clock components). ``mtime`` and the ``mvhd``
creation time are expressed in UTC. All branches return naive datetimes so
the results are directly comparable.

Live Photo pairing helpers (decision 8) group a still photo and its companion
movie by source folder + base name.
"""

from __future__ import annotations

import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path

import exifread

__all__ = [
    "SOURCE_EXIF",
    "SOURCE_QUICKTIME",
    "SOURCE_MTIME",
    "SOURCE_NONE",
    "capture_date",
    "live_photo_base_key",
    "pair_live_photos",
]

# --- source string constants -------------------------------------------------

SOURCE_EXIF = "exif"
SOURCE_QUICKTIME = "quicktime"
SOURCE_MTIME = "mtime"
SOURCE_NONE: str | None = None

# Extensions handled by each branch (lower-case, with leading dot).
_PHOTO_EXTS = frozenset(
    {".heic", ".heif", ".jpg", ".jpeg", ".png", ".gif", ".dng", ".tif", ".tiff"}
)
_VIDEO_EXTS = frozenset({".mov", ".mp4", ".m4v"})

# QuickTime/MP4 epoch: seconds since 1904-01-01 00:00:00 UTC.
_QT_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)

# EXIF DateTimeOriginal format, e.g. "2021:07:15 13:45:30".
_EXIF_DT_FORMAT = "%Y:%m:%d %H:%M:%S"


def capture_date(
    path_on_disk: Path,
    ext: str,
    mtime: float | None,
) -> tuple[datetime | None, str | None]:
    """Return ``(capture_datetime, source)`` for a media file.

    Order: EXIF (photos) or QuickTime metadata (videos), then ``mtime``, then
    ``(None, None)`` meaning *Unknown-date*. Any read/parse failure falls
    through to the next step; no exception escapes.
    """
    ext = ext.lower()

    if ext in _PHOTO_EXTS:
        dt = _read_exif_datetime(path_on_disk)
        if dt is not None:
            return dt, SOURCE_EXIF
    elif ext in _VIDEO_EXTS:
        dt = _read_quicktime_datetime(path_on_disk)
        if dt is not None:
            return dt, SOURCE_QUICKTIME

    if mtime is not None:
        return _from_mtime(mtime), SOURCE_MTIME

    return None, SOURCE_NONE


def _from_mtime(mtime: float) -> datetime:
    """Convert a unix mtime to a naive UTC wall-clock datetime."""
    return datetime.fromtimestamp(mtime, tz=timezone.utc).replace(tzinfo=None)


# --- EXIF (photo) branch ------------------------------------------------------


def _read_exif_datetime(path_on_disk: Path) -> datetime | None:
    """Read EXIF DateTimeOriginal (falling back to DateTime). ``None`` on any
    failure or if the tag is absent/unparseable."""
    try:
        with open(path_on_disk, "rb") as fh:
            tags = exifread.process_file(
                fh, details=False, stop_tag="DateTimeOriginal"
            )
    except OSError:
        return None
    except Exception:  # noqa: BLE001
        # exifread can raise assorted errors on malformed input; never let one
        # escape -- the caller falls back to mtime.
        return None

    for key in ("EXIF DateTimeOriginal", "Image DateTime"):
        tag = tags.get(key)
        if tag is None:
            continue
        parsed = _parse_exif_datetime(str(tag))
        if parsed is not None:
            return parsed
    return None


def _parse_exif_datetime(text: str) -> datetime | None:
    text = text.strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, _EXIF_DT_FORMAT)
    except ValueError:
        return None


# --- QuickTime / MP4 (video) branch ------------------------------------------


def _read_quicktime_datetime(path_on_disk: Path) -> datetime | None:
    """Read a capture date from a QuickTime/MP4 file.

    Preference order (decision / spec): the ``moov/meta`` key
    ``com.apple.quicktime.creationdate``, then the ``moov/mvhd`` creation time
    (1904 epoch, ``0`` treated as missing). ``None`` on any failure.
    """
    try:
        with open(path_on_disk, "rb") as fh:
            data = fh.read()
    except OSError:
        return None

    try:
        moov = _find_atom(data, b"moov")
        if moov is None:
            return None

        creationdate = _find_quicktime_creationdate(moov)
        if creationdate is not None:
            return creationdate

        return _find_mvhd_creation_time(moov)
    except (struct.error, ValueError, IndexError):
        return None


def _iter_atoms(payload: bytes):
    """Yield ``(fourcc, body_bytes)`` for top-level atoms in ``payload``.

    Each atom is ``size(4 BE) + type(4) + body``. A ``size`` of 0 means "to
    end of data"; ``size`` of 1 (64-bit extended size) is not expected in the
    small iPhone metadata atoms we read and is treated as a stop.
    """
    offset = 0
    n = len(payload)
    while offset + 8 <= n:
        size = struct.unpack_from(">I", payload, offset)[0]
        fourcc = payload[offset + 4 : offset + 8]
        if size == 0:
            body = payload[offset + 8 :]
            yield fourcc, body
            return
        if size == 1 or size < 8 or offset + size > n:
            # Extended size or a bogus/overlong size: stop rather than guess.
            return
        yield fourcc, payload[offset + 8 : offset + size]
        offset += size


def _find_atom(payload: bytes, want: bytes) -> bytes | None:
    for fourcc, body in _iter_atoms(payload):
        if fourcc == want:
            return body
    return None


def _find_mvhd_creation_time(moov: bytes) -> datetime | None:
    mvhd = _find_atom(moov, b"mvhd")
    if mvhd is None or len(mvhd) < 1:
        return None
    version = mvhd[0]
    if version == 1:
        # version 1: creation time is a 64-bit value after the 4-byte
        # version/flags header.
        if len(mvhd) < 12:
            return None
        secs = struct.unpack_from(">Q", mvhd, 4)[0]
    else:
        if len(mvhd) < 8:
            return None
        secs = struct.unpack_from(">I", mvhd, 4)[0]
    if secs == 0:
        return None  # 0 means "unknown"
    try:
        return (_QT_EPOCH + timedelta(seconds=secs)).replace(tzinfo=None)
    except OverflowError:
        return None


def _find_quicktime_creationdate(moov: bytes) -> datetime | None:
    """Parse ``moov/meta`` for the apple ``creationdate`` string.

    The QuickTime ``meta`` atom holds a ``keys`` atom (an ordered list of key
    names) and an ``ilst`` atom whose items are indexed 1..n into that list.
    We find the index of ``com.apple.quicktime.creationdate`` and read the
    matching item's ``data`` payload.
    """
    meta = _find_atom(moov, b"meta")
    if meta is None:
        return None

    # Some writers prefix `meta` with a 4-byte version/flags header before the
    # child atoms; others (QuickTime) do not. Detect by checking whether the
    # first child looks like a valid atom.
    body = meta
    if not _looks_like_atom_start(body):
        body = meta[4:]

    keys = _find_atom(body, b"keys")
    ilst = _find_atom(body, b"ilst")
    if keys is None or ilst is None:
        return None

    key_index = _creationdate_key_index(keys)
    if key_index is None:
        return None

    value = _ilst_value_for_index(ilst, key_index)
    if value is None:
        return None
    return _parse_iso_datetime(value)


def _looks_like_atom_start(payload: bytes) -> bool:
    if len(payload) < 8:
        return False
    size = struct.unpack_from(">I", payload, 0)[0]
    fourcc = payload[4:8]
    return 8 <= size <= len(payload) and fourcc.isalnum()


def _creationdate_key_index(keys: bytes) -> int | None:
    """Return the 1-based index of the apple creationdate key, or ``None``."""
    target = b"com.apple.quicktime.creationdate"
    if len(keys) < 8:
        return None
    count = struct.unpack_from(">I", keys, 4)[0]  # after version/flags
    offset = 8
    for i in range(1, count + 1):
        if offset + 8 > len(keys):
            return None
        key_size = struct.unpack_from(">I", keys, offset)[0]
        if key_size < 8 or offset + key_size > len(keys):
            return None
        # key value is after size(4) + namespace(4).
        key_value = keys[offset + 8 : offset + key_size]
        if key_value == target:
            return i
        offset += key_size
    return None


def _ilst_value_for_index(ilst: bytes, index: int) -> str | None:
    """Read the UTF-8 value of the ``ilst`` item whose id == ``index``."""
    want_id = struct.pack(">I", index)
    for fourcc, body in _iter_atoms(ilst):
        if fourcc != want_id:
            continue
        data = _find_atom(body, b"data")
        if data is None or len(data) < 8:
            return None
        # data atom body: type(4) + locale(4) + value.
        value_bytes = data[8:]
        try:
            return value_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            return None
    return None


def _parse_iso_datetime(text: str) -> datetime | None:
    """Parse a QuickTime creationdate like ``2022-03-04T05:06:07-0800``.

    The apple ``creationdate`` string records the *local* wall-clock time at
    capture together with its UTC offset. We keep the wall-clock time and drop
    the offset, giving a naive datetime consistent with the EXIF branch (EXIF
    has no zone and is likewise local wall-clock). This keeps a Live Photo's
    still and movie in the same date folder.
    """
    text = text.strip()
    if not text:
        return None
    candidate = text
    # Normalise "+HHMM"/"-HHMM" to "+HH:MM" for fromisoformat on 3.12.
    if len(candidate) >= 5 and candidate[-5] in "+-" and candidate[-3] != ":":
        candidate = candidate[:-2] + ":" + candidate[-2:]
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    # Drop the zone, keeping the local wall-clock components as-is.
    return dt.replace(tzinfo=None)


# --- Live Photo pairing (decision 8) -----------------------------------------

_LIVE_PHOTO_STILL_EXTS = frozenset({".heic", ".heif", ".jpg", ".jpeg"})
_LIVE_PHOTO_VIDEO_EXTS = frozenset({".mov", ".mp4"})


def live_photo_base_key(path: str) -> tuple[str, str]:
    """Return a ``(folder, base_name)`` key for Live Photo pairing.

    A still photo and its companion movie share this key when they live in the
    same source folder and have the same base name (decision 8). The key is
    case-insensitive on the base name; the folder is kept verbatim.
    """
    p = _as_posix(path)
    folder = p.rsplit("/", 1)[0] if "/" in p else ""
    name = p.rsplit("/", 1)[-1]
    base = name.rsplit(".", 1)[0] if "." in name else name
    return folder, base.lower()


def pair_live_photos(paths: list[str]) -> list[tuple[str, str]]:
    """Pair Live Photo stills with their companion movies.

    Returns a list of ``(still_path, video_path)`` tuples. A pair requires
    exactly one still and one video sharing the same folder + base name
    (decision 8). Groups that are not a one-still-plus-one-video match are
    left unpaired.
    """
    stills: dict[tuple[str, str], str] = {}
    videos: dict[tuple[str, str], str] = {}
    for path in paths:
        ext = _ext_of(path)
        key = live_photo_base_key(path)
        if ext in _LIVE_PHOTO_STILL_EXTS:
            stills.setdefault(key, path)
        elif ext in _LIVE_PHOTO_VIDEO_EXTS:
            videos.setdefault(key, path)

    pairs: list[tuple[str, str]] = []
    for key, still in stills.items():
        video = videos.get(key)
        if video is not None:
            pairs.append((still, video))
    return pairs


def _as_posix(path: str) -> str:
    return path.replace("\\", "/")


def _ext_of(path: str) -> str:
    name = _as_posix(path).rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[-1].lower()
