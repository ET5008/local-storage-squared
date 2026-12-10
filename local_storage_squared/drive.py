"""
Drive service (basic): manage the ``PhoneBackup\\`` root on a backup drive.

This module owns everything the copier/core needs to know about the backup
*drive* layout. It never touches the phone — every path here is on the local
backup drive, scoped to the ``PhoneBackup`` root.

Drive layout (spec "Drive layout")::

    <root>\\PhoneBackup\\
      .local-storage-squared\\marker.json     drive id (UUID), created, app version
      .local-storage-squared\\manifest.sqlite  (owned by manifest.py)
      .local-storage-squared\\logs\\           per-run log files
      .local-storage-squared\\staging\\        unique .partial files (decision 3)
      <DeviceName>\\YYYY\\YYYY-MM\\IMG_1234.HEIC

Seams for testing
-----------------
``volume_filesystem(path) -> str`` wraps ``GetVolumeInformationW`` (ctypes) and
is a module-level function so tests can monkeypatch it without the WinAPI or a
real USB drive. It is written defensively so import and use never crash on a
non-Windows host (this project is Windows, but tests must stay hermetic).

Free space uses ``shutil.disk_usage`` directly (safe to call on ``tmp_path``).
"""

from __future__ import annotations

import datetime as _dt
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# App version
# ---------------------------------------------------------------------------

# Fallback when the package isn't installed with metadata (e.g. a bare source
# checkout). Kept in sync with pyproject's version by hand; metadata wins.
_FALLBACK_APP_VERSION = "0.1.0"


def app_version() -> str:
    """
    Return the application version.

    Reads the installed distribution metadata for ``local-storage-squared``
    via :func:`importlib.metadata.version`; if that fails (package not
    installed, no metadata) falls back to :data:`_FALLBACK_APP_VERSION`.
    """
    try:
        from importlib.metadata import PackageNotFoundError, version

        return version("local-storage-squared")
    except Exception:  # PackageNotFoundError or anything unexpected
        return _FALLBACK_APP_VERSION


# ---------------------------------------------------------------------------
# Layout constants
# ---------------------------------------------------------------------------

BACKUP_DIR_NAME = "PhoneBackup"
META_DIR_NAME = ".local-storage-squared"
MARKER_NAME = "marker.json"
LOGS_DIR_NAME = "logs"
STAGING_DIR_NAME = "staging"


# ---------------------------------------------------------------------------
# Filesystem-type seam (ctypes GetVolumeInformationW)
# ---------------------------------------------------------------------------


def volume_filesystem(path: Path | str) -> str:
    """
    Return the filesystem name of the volume containing *path*
    (e.g. ``"NTFS"``, ``"exFAT"``, ``"FAT32"``).

    Implemented with ``GetVolumeInformationW`` via ctypes. Guarded so that it
    never raises: on a non-Windows host, or if the WinAPI call fails, it
    returns ``""`` (unknown). Tests monkeypatch this function rather than
    calling the real WinAPI.
    """
    try:
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is None:  # not Windows
            return ""

        p = Path(path)
        # GetVolumeInformationW wants a root path ending in a backslash,
        # e.g. "E:\\". Derive the drive/anchor from the given path.
        root = p.drive + "\\" if p.drive else p.anchor
        if not root:
            root = str(p)

        fs_buf = ctypes.create_unicode_buffer(261)  # MAX_PATH + 1
        vol_buf = ctypes.create_unicode_buffer(261)
        ok = windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root),
            vol_buf,
            ctypes.sizeof(vol_buf),
            None,  # volume serial number
            None,  # max component length
            None,  # filesystem flags
            fs_buf,
            ctypes.sizeof(fs_buf),
        )
        if not ok:
            return ""
        return fs_buf.value
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Safe names
# ---------------------------------------------------------------------------

# Characters invalid on NTFS/FAT, plus ASCII control characters (0x00-0x1F).
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Windows reserved device names (case-insensitive), optionally with any
# extension — "CON", "con.txt", "LPT3.foo" are all reserved.
_RESERVED = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", re.IGNORECASE
)

_PLACEHOLDER = "_"


def _sanitize(name: str) -> str:
    """
    Shared sanitising used by both folder and file names:
      - replace invalid characters and control codes with ``_``;
      - strip leading/trailing spaces and dots (illegal/odd on Windows);
      - escape Windows reserved device names by prefixing ``_``;
      - map an empty result to the placeholder ``_``.
    """
    cleaned = _INVALID_CHARS.sub("_", name)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        return _PLACEHOLDER
    if _RESERVED.match(cleaned):
        cleaned = "_" + cleaned
    return cleaned


def safe_folder_name(name: str) -> str:
    """Return a Windows-safe folder name derived from *name* (see rules above)."""
    return _sanitize(name)


def safe_file_name(name: str) -> str:
    """
    Return a Windows-safe file name derived from *name*.

    Same rules as :func:`safe_folder_name`; internal dots (the extension
    separator) are preserved, only *trailing* dots/spaces are stripped.
    """
    return _sanitize(name)


# ---------------------------------------------------------------------------
# BackupRoot
# ---------------------------------------------------------------------------


class BackupRoot:
    """
    Manage the ``PhoneBackup\\`` tree under a chosen drive root.

    All methods operate strictly within ``<root>\\PhoneBackup``; nothing here
    enumerates or deletes anything outside that subtree, and nothing touches
    the phone.
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.backup_dir = self.root / BACKUP_DIR_NAME
        self.meta_dir = self.backup_dir / META_DIR_NAME
        self.marker_path = self.meta_dir / MARKER_NAME
        self.logs_dir = self.meta_dir / LOGS_DIR_NAME
        self.staging_dir = self.meta_dir / STAGING_DIR_NAME
        self.manifest_path = self.meta_dir / "manifest.sqlite"

    # ------------------------------------------------------------------
    # Setup / marker
    # ------------------------------------------------------------------

    def ensure(self) -> dict[str, Any]:
        """
        Create the ``PhoneBackup`` layout if needed and return the marker.

        Directories (backup, meta, logs, staging) are created idempotently.
        If no marker exists one is written with a fresh ``drive_id`` UUID, a
        ``created`` timestamp and the current ``app_version``. An existing
        marker is read back unchanged (the drive id is stable per drive).
        """
        for d in (self.backup_dir, self.meta_dir, self.logs_dir, self.staging_dir):
            d.mkdir(parents=True, exist_ok=True)

        existing = self.read_marker()
        if existing is not None:
            return existing

        marker = {
            "drive_id": str(uuid.uuid4()),
            "created": _dt.datetime.now(_dt.timezone.utc)
            .replace(microsecond=0)
            .isoformat(),
            "app_version": app_version(),
        }
        self._write_marker(marker)
        return marker

    def read_marker(self) -> dict[str, Any] | None:
        """Return the parsed marker, or None if it does not exist / is unreadable."""
        if not self.marker_path.is_file():
            return None
        try:
            import json

            return json.loads(self.marker_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _write_marker(self, marker: dict[str, Any]) -> None:
        import json

        self.marker_path.write_text(
            json.dumps(marker, indent=2, sort_keys=True), encoding="utf-8"
        )

    def is_known(self) -> bool:
        """True if this drive already carries a valid marker file."""
        return self.read_marker() is not None

    # ------------------------------------------------------------------
    # Cleanup (called at startup by the copier/core)
    # ------------------------------------------------------------------

    def cleanup(self) -> int:
        """
        Remove leftovers from an interrupted run, scoped to ``PhoneBackup``:

          - every ``*.partial`` file anywhere under the backup root (a
            destination partial from a killed copier), and
          - everything inside the staging dir (the staging dir itself stays).

        Returns the number of entries removed. Never touches anything outside
        ``PhoneBackup``.
        """
        removed = 0
        if not self.backup_dir.is_dir():
            return removed

        # Stray destination partials anywhere under PhoneBackup.
        for partial in self.backup_dir.rglob("*.partial"):
            try:
                if partial.is_file():
                    partial.unlink()
                    removed += 1
            except OSError:
                pass

        # Staging leftovers (files and any stray subdirs).
        if self.staging_dir.is_dir():
            for entry in self.staging_dir.iterdir():
                try:
                    if entry.is_dir():
                        shutil.rmtree(entry, ignore_errors=True)
                    else:
                        entry.unlink()
                    removed += 1
                except OSError:
                    pass

        return removed

    # ------------------------------------------------------------------
    # Drive facts
    # ------------------------------------------------------------------

    def free_space(self) -> int:
        """Return free bytes on the volume holding the backup root."""
        return shutil.disk_usage(self.root).free

    def filesystem_type(self) -> str:
        """
        Return the filesystem name (e.g. ``"NTFS"``, ``"exFAT"``) via the
        :func:`volume_filesystem` seam, or ``""`` if unknown.
        """
        return volume_filesystem(self.root)
