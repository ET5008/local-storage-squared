"""Tests for local_storage_squared.dates.

All fixtures are built in code (minimal JPEG APP1/EXIF bytes and minimal
MP4/MOV atom trees) and written to pytest's tmp_path. No binary blobs are
committed.
"""

from __future__ import annotations

import struct
from datetime import datetime, timezone
from pathlib import Path

from local_storage_squared import dates
from local_storage_squared.dates import (
    SOURCE_EXIF,
    SOURCE_MTIME,
    SOURCE_QUICKTIME,
    capture_date,
    live_photo_base_key,
    pair_live_photos,
)

# ---------------------------------------------------------------------------
# Synthetic fixture builders
# ---------------------------------------------------------------------------

# QuickTime/MP4 epoch: seconds since 1904-01-01 UTC.
_QT_EPOCH = datetime(1904, 1, 1, tzinfo=timezone.utc)


def _build_jpeg_with_exif(dt_text: str) -> bytes:
    """Minimal JPEG with an APP1/EXIF block holding DateTimeOriginal.

    ``dt_text`` is the EXIF datetime string ``"YYYY:MM:DD HH:MM:SS"`` (19
    chars); it is NUL-terminated to 20 bytes.
    """
    dto = dt_text.encode("ascii") + b"\x00"
    assert len(dto) == 20, "EXIF datetime must be 19 chars"

    # TIFF header (little-endian) + IFD0 pointing at an EXIF sub-IFD that
    # carries the DateTimeOriginal (0x9003) ASCII tag.
    header = b"II" + struct.pack("<H", 42) + struct.pack("<I", 8)
    exif_ifd_offset = 8 + 2 + 12 + 4  # after IFD0
    ifd0 = struct.pack("<H", 1)
    ifd0 += struct.pack("<HHII", 0x8769, 4, 1, exif_ifd_offset)  # ExifIFDPointer
    ifd0 += struct.pack("<I", 0)
    str_offset = exif_ifd_offset + (2 + 12 + 4)
    exif_ifd = struct.pack("<H", 1)
    exif_ifd += struct.pack("<HHII", 0x9003, 2, 20, str_offset)  # DateTimeOriginal
    exif_ifd += struct.pack("<I", 0)
    tiff = header + ifd0 + exif_ifd + dto

    exif_payload = b"Exif\x00\x00" + tiff
    app1 = b"\xff\xe1" + struct.pack(">H", len(exif_payload) + 2) + exif_payload
    return b"\xff\xd8" + app1 + b"\xff\xd9"


def _atom(fourcc: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload) + 8) + fourcc + payload


def _build_mvhd(creation_secs: int) -> bytes:
    payload = b"\x00\x00\x00\x00"  # version 0 + flags
    payload += struct.pack(">I", creation_secs)  # creation time
    payload += struct.pack(">I", creation_secs)  # modification time
    payload += struct.pack(">I", 600)  # timescale
    payload += struct.pack(">I", 0)  # duration
    payload += b"\x00" * 80  # remainder (rate/volume/matrix/...)
    return _atom(b"mvhd", payload)


def _build_meta_creationdate(creationdate: str) -> bytes:
    """QuickTime ``meta`` atom with the apple creationdate key + value."""
    key_name = b"com.apple.quicktime.creationdate"
    key_entry = struct.pack(">I", 8 + len(key_name)) + b"mdta" + key_name
    keys_payload = b"\x00\x00\x00\x00" + struct.pack(">I", 1) + key_entry
    keys = _atom(b"keys", keys_payload)

    value = creationdate.encode("utf-8")
    data_payload = struct.pack(">I", 1) + struct.pack(">I", 0) + value  # utf8
    data = _atom(b"data", data_payload)
    item = _atom(struct.pack(">I", 1), data)  # key index 1
    ilst = _atom(b"ilst", item)
    return _atom(b"meta", keys + ilst)


def _build_mov(
    *,
    creation_secs: int | None = None,
    creationdate: str | None = None,
) -> bytes:
    """Minimal MOV/MP4: ftyp + moov[(meta)(mvhd)]."""
    moov_payload = b""
    if creationdate is not None:
        moov_payload += _build_meta_creationdate(creationdate)
    if creation_secs is not None:
        moov_payload += _build_mvhd(creation_secs)
    ftyp = _atom(b"ftyp", b"qt  " + b"\x00\x00\x00\x00" + b"qt  ")
    return ftyp + _atom(b"moov", moov_payload)


def _qt_secs(dt: datetime) -> int:
    return int((dt - _QT_EPOCH).total_seconds())


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


# ---------------------------------------------------------------------------
# Photo / EXIF branch
# ---------------------------------------------------------------------------


def test_jpeg_exif_datetimeoriginal(tmp_path: Path) -> None:
    p = _write(tmp_path, "IMG_0001.JPG", _build_jpeg_with_exif("2021:07:15 13:45:30"))
    dt, source = capture_date(p, ".JPG", mtime=1.0)
    assert source == SOURCE_EXIF
    assert dt == datetime(2021, 7, 15, 13, 45, 30)


def test_heic_uses_exif_branch(tmp_path: Path) -> None:
    # exifread parses the same TIFF/EXIF structure regardless of container;
    # a .HEIC extension must take the EXIF (photo) branch, not the video one.
    p = _write(tmp_path, "IMG_0002.HEIC", _build_jpeg_with_exif("2019:01:02 03:04:05"))
    dt, source = capture_date(p, ".HEIC", mtime=1.0)
    assert source == SOURCE_EXIF
    assert dt == datetime(2019, 1, 2, 3, 4, 5)


def test_photo_without_exif_falls_back_to_mtime(tmp_path: Path) -> None:
    p = _write(tmp_path, "IMG_0003.JPG", b"\xff\xd8\xff\xd9")  # no APP1
    mtime = datetime(2020, 5, 6, 7, 8, 9, tzinfo=timezone.utc).timestamp()
    dt, source = capture_date(p, ".JPG", mtime=mtime)
    assert source == SOURCE_MTIME
    assert dt == datetime.fromtimestamp(mtime, tz=timezone.utc).replace(tzinfo=None)


def test_corrupt_jpeg_header_falls_back_to_mtime(tmp_path: Path) -> None:
    # Looks like it starts with APP1 but the length/offsets are garbage.
    corrupt = b"\xff\xd8\xff\xe1\x00\x08Exif\x00\x00\xde\xad\xbe\xef"
    p = _write(tmp_path, "IMG_0004.JPG", corrupt)
    mtime = 1_600_000_000.0
    dt, source = capture_date(p, ".JPG", mtime=mtime)
    assert source == SOURCE_MTIME
    assert dt == datetime.fromtimestamp(mtime, tz=timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Video / QuickTime branch
# ---------------------------------------------------------------------------


def test_mov_quicktime_creationdate_key(tmp_path: Path) -> None:
    data = _build_mov(creation_secs=_qt_secs(datetime(1990, 1, 1, tzinfo=timezone.utc)),
                      creationdate="2022-03-04T05:06:07-0800")
    p = _write(tmp_path, "IMG_0005.MOV", data)
    dt, source = capture_date(p, ".MOV", mtime=1.0)
    assert source == SOURCE_QUICKTIME
    # creationdate key preferred over mvhd. The -0800 offset is dropped and the
    # local wall-clock components (05:06:07) are kept.
    assert dt == datetime(2022, 3, 4, 5, 6, 7)


def test_mov_mvhd_creation_time_when_no_meta(tmp_path: Path) -> None:
    want = datetime(2015, 8, 9, 10, 11, 12, tzinfo=timezone.utc)
    data = _build_mov(creation_secs=_qt_secs(want), creationdate=None)
    p = _write(tmp_path, "IMG_0006.MOV", data)
    dt, source = capture_date(p, ".MOV", mtime=1.0)
    assert source == SOURCE_QUICKTIME
    assert dt == want.replace(tzinfo=None)


def test_mp4_extension_uses_quicktime_branch(tmp_path: Path) -> None:
    want = datetime(2016, 6, 7, 8, 9, 10, tzinfo=timezone.utc)
    data = _build_mov(creation_secs=_qt_secs(want), creationdate=None)
    p = _write(tmp_path, "IMG_0007.MP4", data)
    dt, source = capture_date(p, ".MP4", mtime=1.0)
    assert source == SOURCE_QUICKTIME
    assert dt == want.replace(tzinfo=None)


def test_mvhd_zero_creation_time_is_missing(tmp_path: Path) -> None:
    # mvhd creation time 0 means "unknown" -> fall back to mtime.
    data = _build_mov(creation_secs=0, creationdate=None)
    p = _write(tmp_path, "IMG_0008.MOV", data)
    mtime = 1_650_000_000.0
    dt, source = capture_date(p, ".MOV", mtime=mtime)
    assert source == SOURCE_MTIME
    assert dt == datetime.fromtimestamp(mtime, tz=timezone.utc).replace(tzinfo=None)


def test_corrupt_mov_header_falls_back_to_mtime(tmp_path: Path) -> None:
    corrupt = b"\x00\x00\x00\x10moovTRUNCATED"  # claims a size past EOF
    p = _write(tmp_path, "IMG_0009.MOV", corrupt)
    mtime = 1_610_000_000.0
    dt, source = capture_date(p, ".MOV", mtime=mtime)
    assert source == SOURCE_MTIME
    assert dt == datetime.fromtimestamp(mtime, tz=timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# mtime / Unknown-date
# ---------------------------------------------------------------------------


def test_unknown_extension_uses_mtime(tmp_path: Path) -> None:
    p = _write(tmp_path, "note.txt", b"hello")
    mtime = 1_620_000_000.0
    dt, source = capture_date(p, ".txt", mtime=mtime)
    assert source == SOURCE_MTIME
    assert dt is not None


def test_none_mtime_means_unknown_date(tmp_path: Path) -> None:
    p = _write(tmp_path, "IMG_0010.JPG", b"\xff\xd8\xff\xd9")
    dt, source = capture_date(p, ".JPG", mtime=None)
    assert dt is None
    assert source in (None, "none")


def test_missing_file_falls_back_to_mtime(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.HEIC"
    mtime = 1_630_000_000.0
    dt, source = capture_date(missing, ".HEIC", mtime=mtime)
    assert source == SOURCE_MTIME
    assert dt == datetime.fromtimestamp(mtime, tz=timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Live Photo pairing (decision 8)
# ---------------------------------------------------------------------------


def test_live_photo_base_key_groups_photo_and_video() -> None:
    a = live_photo_base_key("/DCIM/105APPLE/IMG_1234.HEIC")
    b = live_photo_base_key("/DCIM/105APPLE/IMG_1234.MOV")
    assert a == b
    # Different folder, same base name -> different key.
    c = live_photo_base_key("/DCIM/106APPLE/IMG_1234.MOV")
    assert c != a


def test_pair_live_photos_matches_heic_mov_in_same_folder() -> None:
    paths = [
        "/DCIM/105APPLE/IMG_1234.HEIC",
        "/DCIM/105APPLE/IMG_1234.MOV",
        "/DCIM/105APPLE/IMG_9999.JPG",  # unpaired
        "/DCIM/106APPLE/IMG_1234.MOV",  # different folder, no photo
    ]
    pairs = pair_live_photos(paths)
    assert ("/DCIM/105APPLE/IMG_1234.HEIC", "/DCIM/105APPLE/IMG_1234.MOV") in pairs
    paired = {p for pair in pairs for p in pair}
    assert "/DCIM/105APPLE/IMG_9999.JPG" not in paired
    assert "/DCIM/106APPLE/IMG_1234.MOV" not in paired


def test_pair_live_photos_requires_photo_plus_video() -> None:
    # Two photos with the same base name are NOT a Live Photo pair.
    paths = [
        "/DCIM/105APPLE/IMG_1234.HEIC",
        "/DCIM/105APPLE/IMG_1234.JPG",
    ]
    assert pair_live_photos(paths) == []


def test_module_exposes_source_constants() -> None:
    assert dates.SOURCE_EXIF == "exif"
    assert dates.SOURCE_QUICKTIME == "quicktime"
    assert dates.SOURCE_MTIME == "mtime"
