"""
SQLite manifest: track copied files and runs on the backup drive.

Schema
------
devices
  udid        TEXT PRIMARY KEY
  folder_name TEXT NOT NULL UNIQUE   -- cleaned display name, suffix-disambiguated

files
  id           INTEGER PRIMARY KEY AUTOINCREMENT
  device_id    TEXT NOT NULL
  source_path  TEXT NOT NULL
  source_size  INTEGER NOT NULL
  source_mtime INTEGER NOT NULL
  content_hash TEXT                  -- NULL on failed rows
  dest_path    TEXT                  -- NULL on failed rows
  captured_at  TEXT                  -- NULL on failed rows; ISO 8601
  backed_up_at TEXT                  -- ISO 8601
  status       TEXT NOT NULL         -- 'ok' or 'failed'

  Unique key: (device_id, source_path, source_size, source_mtime)
  Index on content_hash for dedup lookups.

runs
  id         INTEGER PRIMARY KEY AUTOINCREMENT
  started_at TEXT NOT NULL   -- ISO 8601
  ended_at   TEXT            -- NULL until finish_run is called
  copied     INTEGER
  skipped    INTEGER
  failed     INTEGER
  bytes      INTEGER

DB safety (decision 14)
-----------------------
- PRAGMA journal_mode=DELETE  (rollback journal, not WAL)
- PRAGMA synchronous=FULL
- PRAGMA integrity_check on every open → ManifestCorrupt if it fails
- Never silently replace or delete a corrupt DB
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class ManifestCorrupt(RuntimeError):
    """Raised when PRAGMA integrity_check fails on open."""


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------

_DDL = """
PRAGMA journal_mode=DELETE;
PRAGMA synchronous=FULL;

CREATE TABLE IF NOT EXISTS devices (
    udid        TEXT PRIMARY KEY,
    folder_name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS files (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id    TEXT NOT NULL,
    source_path  TEXT NOT NULL,
    source_size  INTEGER NOT NULL,
    source_mtime INTEGER NOT NULL,
    content_hash TEXT,
    dest_path    TEXT,
    captured_at  TEXT,
    backed_up_at TEXT,
    status       TEXT NOT NULL,
    UNIQUE (device_id, source_path, source_size, source_mtime)
);

CREATE INDEX IF NOT EXISTS idx_files_hash ON files (content_hash);

CREATE TABLE IF NOT EXISTS runs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    copied     INTEGER,
    skipped    INTEGER,
    failed     INTEGER,
    bytes      INTEGER
);
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_WINDOWS_RESERVED = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])$", re.IGNORECASE
)
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _clean_folder_name(name: str) -> str:
    """
    Produce a Windows-safe folder name from an arbitrary device display name.
    - Replace invalid characters and control codes with underscores.
    - Strip leading/trailing spaces and dots.
    - Replace Windows reserved names with a fallback.
    - Truncate to 60 characters.
    """
    cleaned = _INVALID_CHARS.sub("_", name)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        cleaned = "iPhone"
    if _WINDOWS_RESERVED.match(cleaned):
        cleaned = cleaned + "_phone"
    return cleaned[:60]


def _row_to_dict(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> dict[str, Any]:
    """Convert a sqlite3 row tuple to a dict keyed by column name."""
    return {col[0]: val for col, val in zip(cursor.description, row)}


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


class Manifest:
    """
    Thin wrapper around a SQLite connection that manages the manifest DB.

    Use ``Manifest.create(path)`` to initialise a new DB (overwrites if
    already present) or ``Manifest.open(path)`` to open an existing one.

    The caller is responsible for committing transactions; ``upsert_file``
    is designed to be called under the copier's commit lock so that the file
    rename and DB insert happen atomically.
    """

    def __init__(self, con: sqlite3.Connection) -> None:
        self._con = con

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def create(cls, path: Path) -> "Manifest":
        """
        Create a new manifest at *path*.  If a file already exists it is
        replaced (truncated by sqlite3 on connect + executescript).
        """
        con = cls._connect(path)
        con.executescript(_DDL)
        con.commit()
        return cls(con)

    @classmethod
    def open(cls, path: Path) -> "Manifest":
        """
        Open an existing manifest at *path*.

        Raises
        ------
        FileNotFoundError
            If *path* does not exist.
        ManifestCorrupt
            If the file is not a valid SQLite database or if
            ``PRAGMA integrity_check`` reports any problem.
        """
        if not path.exists():
            raise FileNotFoundError(f"Manifest not found: {path}")
        con: sqlite3.Connection | None = None
        try:
            # check_same_thread=False: the copier's worker pool (copy_many)
            # touches the connection from worker threads, but only ever under
            # the shared commit_lock, so access stays serialised and safe.
            con = sqlite3.connect(str(path), check_same_thread=False)
            con.execute("PRAGMA journal_mode=DELETE")
            con.execute("PRAGMA synchronous=FULL")
            con.row_factory = sqlite3.Row
            cur = con.execute("PRAGMA integrity_check")
            result = cur.fetchone()
            if result is None or result[0] != "ok":
                con.close()
                raise ManifestCorrupt(
                    f"Manifest integrity check failed: {result}. "
                    f"Path: {path}. The file has NOT been replaced."
                )
        except sqlite3.DatabaseError as exc:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
            raise ManifestCorrupt(
                f"Manifest could not be read (DatabaseError: {exc}). "
                f"Path: {path}. The file has NOT been replaced."
            ) from exc
        return cls(con)

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        """Open a sqlite3 connection with required pragmas."""
        # check_same_thread=False: see Manifest.open — the connection is only
        # ever used under the copier's commit_lock, so cross-thread use is safe.
        con = sqlite3.connect(str(path), check_same_thread=False)
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA synchronous=FULL")
        con.row_factory = sqlite3.Row
        return con

    # ------------------------------------------------------------------
    # Device folders (decision 12)
    # ------------------------------------------------------------------

    def get_device_folder(self, udid: str, name: str) -> str:
        """
        Return the fixed backup folder name for a device UDID.

        On first call for a UDID, the folder is derived from *name* and
        stored.  Subsequent calls for the same UDID always return the stored
        folder regardless of *name* (renaming the phone keeps its folder).

        If the cleaned *name* clashes with a folder already assigned to a
        different UDID, a short UDID suffix is appended to disambiguate.
        """
        # Already assigned?
        cur = self._con.execute(
            "SELECT folder_name FROM devices WHERE udid = ?", (udid,)
        )
        row = cur.fetchone()
        if row is not None:
            return row[0]

        # Derive a candidate folder name from the display name.
        base = _clean_folder_name(name)
        folder = self._unique_folder_name(base, udid)

        self._con.execute(
            "INSERT INTO devices (udid, folder_name) VALUES (?, ?)",
            (udid, folder),
        )
        self._con.commit()
        return folder

    def _unique_folder_name(self, base: str, udid: str) -> str:
        """
        Return *base* if it is not already taken, otherwise append the last
        8 characters of *udid* (after stripping hyphens) as a suffix.
        """
        cur = self._con.execute(
            "SELECT 1 FROM devices WHERE folder_name = ?", (base,)
        )
        if cur.fetchone() is None:
            return base
        # Clash: use a short UDID suffix.
        suffix = udid.replace("-", "")[-8:]
        candidate = f"{base}_{suffix}"
        # In the extremely unlikely case that the suffixed name is also taken,
        # keep appending more of the UDID.
        full_suffix = udid.replace("-", "")
        offset = 8
        while True:
            cur = self._con.execute(
                "SELECT 1 FROM devices WHERE folder_name = ?", (candidate,)
            )
            if cur.fetchone() is None:
                return candidate
            # Extend the suffix by another 4 characters.
            offset = min(offset + 4, len(full_suffix))
            candidate = f"{base}_{full_suffix[-offset:]}"
            if offset >= len(full_suffix):
                # Last resort: append the full UDID (stripped of hyphens).
                return f"{base}_{full_suffix}"

    # ------------------------------------------------------------------
    # Key lookup (skip-by-key, decision 13)
    # ------------------------------------------------------------------

    def lookup_key(
        self,
        device_id: str,
        source_path: str,
        source_size: int,
        source_mtime: int,
    ) -> dict[str, Any] | None:
        """
        Return the manifest row matching the natural key
        ``(device_id, source_path, source_size, source_mtime)``,
        or None if no such row exists.

        The planner uses this to decide whether to skip a file.
        Per the spec, only rows with ``status='ok'`` should be skipped;
        the caller is responsible for checking ``row['status']``.
        """
        cur = self._con.execute(
            """
            SELECT * FROM files
             WHERE device_id    = ?
               AND source_path  = ?
               AND source_size  = ?
               AND source_mtime = ?
            """,
            (device_id, source_path, source_size, source_mtime),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return _row_to_dict(cur, tuple(row))

    # ------------------------------------------------------------------
    # Hash lookup (dedup)
    # ------------------------------------------------------------------

    def find_by_hash(self, content_hash: str) -> dict[str, Any] | None:
        """
        Return the first ``ok`` manifest row whose ``content_hash`` matches,
        or None.  Used by the copier for dedup: if the hash already exists on
        the drive, record a new manifest row pointing at the existing file
        instead of copying it again.
        """
        cur = self._con.execute(
            "SELECT * FROM files WHERE content_hash = ? AND status = 'ok' LIMIT 1",
            (content_hash,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return _row_to_dict(cur, tuple(row))

    # ------------------------------------------------------------------
    # Upsert file (called inside the copier's commit lock)
    # ------------------------------------------------------------------

    def upsert_file(
        self,
        *,
        device_id: str,
        source_path: str,
        source_size: int,
        source_mtime: int,
        content_hash: str | None,
        dest_path: str | None,
        captured_at: str | None,
        backed_up_at: str | None,
        status: str,
    ) -> None:
        """
        Insert or update a file row.

        The natural key is ``(device_id, source_path, source_size,
        source_mtime)``.  On conflict (a retry of a failed row), the existing
        row is updated in place — the ``id`` is preserved (decision 13).

        The caller must call ``connection.commit()`` after this method returns.
        This allows the copier to rename the file and commit in one step.

        ``content_hash``, ``dest_path`` and ``captured_at`` may be None for
        failed rows.
        """
        self._con.execute(
            """
            INSERT INTO files
                (device_id, source_path, source_size, source_mtime,
                 content_hash, dest_path, captured_at, backed_up_at, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (device_id, source_path, source_size, source_mtime)
            DO UPDATE SET
                content_hash = excluded.content_hash,
                dest_path    = excluded.dest_path,
                captured_at  = excluded.captured_at,
                backed_up_at = excluded.backed_up_at,
                status       = excluded.status
            """,
            (
                device_id, source_path, source_size, source_mtime,
                content_hash, dest_path, captured_at, backed_up_at, status,
            ),
        )

    # ------------------------------------------------------------------
    # Bulk key set for 50 k-item speed (feature 4)
    # ------------------------------------------------------------------

    def ok_keys_for_device(self, device_id: str) -> set[tuple[str, int, int]]:
        """
        Return the set of ``(source_path, source_size, source_mtime)`` tuples
        for all rows with ``status='ok'`` for the given device.

        Loading the full set once at planner startup avoids N individual
        ``lookup_key`` calls and meets the ≤ 60 s target for 50,000 items.
        """
        cur = self._con.execute(
            """
            SELECT source_path, source_size, source_mtime
              FROM files
             WHERE device_id = ? AND status = 'ok'
            """,
            (device_id,),
        )
        return {(row[0], row[1], row[2]) for row in cur.fetchall()}

    def ok_rows_for_device(
        self, device_id: str
    ) -> dict[tuple[str, int, int], dict[str, Any]]:
        """
        Return a map from the natural key ``(source_path, source_size,
        source_mtime)`` to ``{"dest_path", "source_size"}`` for every
        ``status='ok'`` row of *device_id*.

        The planner's decision-7 recheck needs each ``ok`` row's destination
        path and expected size to confirm the file is still on the drive. Like
        :meth:`ok_keys_for_device`, this is loaded once per run (a single
        query) rather than queried per file, so it stays within the 50,000-item
        / 60 s target.
        """
        cur = self._con.execute(
            """
            SELECT source_path, source_size, source_mtime, dest_path
              FROM files
             WHERE device_id = ? AND status = 'ok'
            """,
            (device_id,),
        )
        rows: dict[tuple[str, int, int], dict[str, Any]] = {}
        for source_path, source_size, source_mtime, dest_path in cur.fetchall():
            rows[(source_path, source_size, source_mtime)] = {
                "dest_path": dest_path,
                "source_size": source_size,
            }
        return rows

    # ------------------------------------------------------------------
    # Runs
    # ------------------------------------------------------------------

    def start_run(self, *, started_at: str) -> int:
        """
        Insert a new run row and return its ``id``.  The row is created with
        ``ended_at`` = NULL; call ``finish_run`` when the run completes.
        (Decision 13: the run row is created at the start of the run.)
        """
        cur = self._con.execute(
            "INSERT INTO runs (started_at) VALUES (?)",
            (started_at,),
        )
        self._con.commit()
        assert cur.lastrowid is not None
        return cur.lastrowid

    def finish_run(
        self,
        *,
        run_id: int,
        ended_at: str,
        copied: int,
        skipped: int,
        failed: int,
        bytes: int,
    ) -> None:
        """Update the run row created by ``start_run`` with final statistics."""
        self._con.execute(
            """
            UPDATE runs
               SET ended_at = ?,
                   copied   = ?,
                   skipped  = ?,
                   failed   = ?,
                   bytes    = ?
             WHERE id = ?
            """,
            (ended_at, copied, skipped, failed, bytes, run_id),
        )
        self._con.commit()

    def last_run(self) -> dict[str, Any] | None:
        """
        Return the most recently *finished* run row (highest ``id`` with a
        non-NULL ``ended_at``), or None if no run has ever completed.
        """
        cur = self._con.execute(
            """
            SELECT * FROM runs
             WHERE ended_at IS NOT NULL
             ORDER BY id DESC
             LIMIT 1
            """
        )
        row = cur.fetchone()
        if row is None:
            return None
        return _row_to_dict(cur, tuple(row))
