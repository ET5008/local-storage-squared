"""
Tests for local_storage_squared/drive.py (A5 — Drive basic).

Covers:
  test_backup_root_creates_layout        -- PhoneBackup/.local-storage-squared/{logs,staging}
  test_marker_created_with_fields        -- marker.json has drive_id (UUID), created, app_version
  test_marker_drive_id_is_valid_uuid     -- drive_id parses as a UUID
  test_marker_read_back_stable           -- re-opening reads the same marker, no new drive_id
  test_marker_is_known                   -- is_known() False before, True after ensure
  test_app_version_from_metadata         -- app_version comes from package metadata when present
  test_cleanup_removes_partial_files      -- stray *.partial removed, real files kept
  test_cleanup_removes_staging_contents   -- staging emptied, staging dir kept
  test_cleanup_only_touches_backup_root   -- files outside PhoneBackup untouched
  test_free_space_returns_int             -- free_space() returns a positive int via shutil
  test_filesystem_type_uses_seam          -- filesystem_type() delegates to volume_filesystem seam
  test_volume_filesystem_non_windows      -- volume_filesystem defensive on import/non-Windows
  safe_folder_name / safe_file_name:
    test_safe_name_reserved_device_names
    test_safe_name_invalid_chars
    test_safe_name_trailing_dots_and_spaces
    test_safe_name_control_chars
    test_safe_name_empty_placeholder
    test_safe_file_name_preserves_extension_reserved
    test_safe_name_passthrough_ok
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from local_storage_squared import drive
from local_storage_squared.drive import (
    BackupRoot,
    safe_file_name,
    safe_folder_name,
)


# ---------------------------------------------------------------------------
# Layout + marker
# ---------------------------------------------------------------------------


def test_backup_root_creates_layout(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    root.ensure()
    assert (tmp_path / "PhoneBackup").is_dir()
    meta = tmp_path / "PhoneBackup" / ".local-storage-squared"
    assert meta.is_dir()
    assert (meta / "logs").is_dir()
    assert (meta / "staging").is_dir()


def test_marker_created_with_fields(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    root.ensure()
    marker_path = tmp_path / "PhoneBackup" / ".local-storage-squared" / "marker.json"
    assert marker_path.is_file()
    data = json.loads(marker_path.read_text(encoding="utf-8"))
    assert "drive_id" in data
    assert "created" in data
    assert "app_version" in data


def test_marker_drive_id_is_valid_uuid(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    marker = root.ensure()
    # Should not raise.
    uuid.UUID(marker["drive_id"])


def test_marker_read_back_stable(tmp_path: Path) -> None:
    root1 = BackupRoot(tmp_path)
    marker1 = root1.ensure()

    root2 = BackupRoot(tmp_path)
    marker2 = root2.ensure()

    assert marker1["drive_id"] == marker2["drive_id"]
    assert marker1["created"] == marker2["created"]


def test_read_marker_returns_none_before_ensure(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    assert root.read_marker() is None
    assert root.is_known() is False


def test_marker_is_known(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    assert root.is_known() is False
    root.ensure()
    assert root.is_known() is True


def test_app_version_from_metadata(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    marker = root.ensure()
    # 0.1.0 is declared in pyproject; metadata should resolve to a non-empty
    # string. If metadata is unavailable the fallback constant is used.
    assert isinstance(marker["app_version"], str)
    assert marker["app_version"]


# ---------------------------------------------------------------------------
# Free space + filesystem type seams
# ---------------------------------------------------------------------------


def test_free_space_returns_int(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    root.ensure()
    free = root.free_space()
    assert isinstance(free, int)
    assert free > 0


def test_filesystem_type_uses_seam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = BackupRoot(tmp_path)
    root.ensure()
    monkeypatch.setattr(drive, "volume_filesystem", lambda path: "exFAT")
    assert root.filesystem_type() == "exFAT"


def test_volume_filesystem_is_callable_and_defensive(tmp_path: Path) -> None:
    # Must not raise even if the WinAPI is unavailable; returns a string.
    result = drive.volume_filesystem(tmp_path)
    assert isinstance(result, str)


# ---------------------------------------------------------------------------
# Cleanup: stray partials + staging, scoped to the backup root only
# ---------------------------------------------------------------------------


def test_cleanup_removes_partial_files(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    root.ensure()
    pb = tmp_path / "PhoneBackup"

    partial = pb / "MyPhone" / "2023" / "2023-11" / "IMG_0001.HEIC.partial"
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(b"incomplete")

    keep = pb / "MyPhone" / "2023" / "2023-11" / "IMG_0002.HEIC"
    keep.write_bytes(b"done")

    root.cleanup()

    assert not partial.exists(), "stray *.partial must be removed"
    assert keep.exists(), "completed files must be kept"


def test_cleanup_removes_staging_contents(tmp_path: Path) -> None:
    root = BackupRoot(tmp_path)
    root.ensure()
    staging = root.staging_dir
    leftover = staging / f"{uuid.uuid4()}.partial"
    leftover.write_bytes(b"leftover")

    root.cleanup()

    assert staging.is_dir(), "staging dir itself must remain"
    assert list(staging.iterdir()) == [], "staging must be emptied"


def test_cleanup_only_touches_backup_root(tmp_path: Path) -> None:
    # A .partial file OUTSIDE PhoneBackup (e.g. elsewhere on the drive) must
    # never be deleted: cleanup is scoped to the backup root.
    root = BackupRoot(tmp_path)
    root.ensure()
    outside = tmp_path / "SomethingElse" / "other.partial"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(b"not ours")

    root.cleanup()

    assert outside.exists(), "cleanup must not touch files outside PhoneBackup"


# ---------------------------------------------------------------------------
# Safe names
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reserved",
    ["CON", "PRN", "AUX", "NUL", "COM1", "COM9", "LPT1", "LPT9", "con", "Lpt3"],
)
def test_safe_name_reserved_device_names(reserved: str) -> None:
    out = safe_folder_name(reserved)
    assert out.upper() != reserved.upper(), f"{reserved} must be escaped"
    assert out


def test_safe_file_name_reserved_with_extension() -> None:
    # The base before the extension is what Windows reserves (CON.txt is bad).
    out = safe_file_name("CON.txt")
    assert not out.upper().startswith("CON.")
    assert out.endswith(".txt")


def test_safe_name_invalid_chars() -> None:
    out = safe_folder_name('a<b>c:d"e/f\\g|h?i*j')
    for ch in '<>:"/\\|?*':
        assert ch not in out


def test_safe_name_trailing_dots_and_spaces() -> None:
    out = safe_folder_name("My Folder...   ")
    assert not out.endswith(".")
    assert not out.endswith(" ")
    # Leading junk stripped too.
    out2 = safe_folder_name("   .hidden")
    assert not out2.startswith(" ")


def test_safe_name_control_chars() -> None:
    out = safe_folder_name("a\x00b\x1fc\td")
    assert "\x00" not in out
    assert "\x1f" not in out
    assert "\t" not in out


def test_safe_name_empty_placeholder() -> None:
    assert safe_folder_name("") == "_"
    assert safe_folder_name("   ...   ") == "_"
    assert safe_file_name("") == "_"


def test_safe_name_passthrough_ok() -> None:
    assert safe_folder_name("MyPhone") == "MyPhone"
    assert safe_file_name("IMG_1234.HEIC") == "IMG_1234.HEIC"


def test_safe_file_name_keeps_single_dot_extension() -> None:
    # Internal dots are fine on Windows; only trailing dots/spaces are stripped.
    out = safe_file_name("IMG_1234.HEIC")
    assert out == "IMG_1234.HEIC"
