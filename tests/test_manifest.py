"""
Tests for local_storage_squared/manifest.py.

Covers:
  test_schema_creation           -- tables devices, files, runs created correctly
  test_upsert_retry_updates_same_row -- retrying a failed row updates it, not a new row
  test_unique_key_constraint     -- same (device_id, source_path, source_size, source_mtime)
                                    raises IntegrityError if inserted twice without upsert
  test_integrity_check_raises_manifest_corrupt -- corrupt DB bytes → ManifestCorrupt, not replaced
  test_device_folder_name_clash  -- two UDIDs that clean to the same folder get distinct folders
  test_device_folder_rename_keeps_folder -- renaming the phone keeps its folder
  test_device_folder_stable      -- same UDID always returns the same folder
  test_find_by_hash_returns_row  -- find_by_hash returns a row when hash exists
  test_find_by_hash_returns_none -- find_by_hash returns None when hash absent
  test_ok_keys_for_device        -- returns set of keys for ok-status rows
  test_start_and_finish_run      -- start_run creates row; finish_run updates it
  test_last_run                  -- last_run returns most recently finished run
  test_upsert_failed_nulls       -- failed row has NULL hash/dest/captured_at
  test_open_nonexistent_raises   -- opening a non-existent path raises FileNotFoundError
  test_create_then_open          -- create then open returns same schema
"""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path

import pytest

from local_storage_squared.manifest import Manifest, ManifestCorrupt


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _create(tmp_path: Path) -> Manifest:
    """Create a fresh manifest at tmp_path/manifest.sqlite."""
    db_path = tmp_path / "manifest.sqlite"
    return Manifest.create(db_path)


def _open(tmp_path: Path) -> Manifest:
    """Open the manifest at tmp_path/manifest.sqlite."""
    db_path = tmp_path / "manifest.sqlite"
    return Manifest.open(db_path)


def _sample_file_kwargs(**overrides: object) -> dict:
    """Return a minimal set of kwargs for upsert_file."""
    base = dict(
        device_id="UDID-001",
        source_path="/DCIM/100APPLE/IMG_0001.HEIC",
        source_size=1024,
        source_mtime=1700000000,
        content_hash="abc123",
        dest_path="MyPhone/2023/2023-11/IMG_0001.HEIC",
        captured_at="2023-11-14T10:00:00",
        backed_up_at="2023-11-14T12:00:00",
        status="ok",
    )
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Schema creation
# ---------------------------------------------------------------------------


def test_schema_creation(tmp_path: Path) -> None:
    """Creating a manifest should produce tables: devices, files, runs."""
    m = _create(tmp_path)
    con = m._con  # access internal connection for schema inspection
    cur = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    )
    tables = {row[0] for row in cur.fetchall()}
    assert "devices" in tables
    assert "files" in tables
    assert "runs" in tables


def test_schema_files_columns(tmp_path: Path) -> None:
    """files table must have the expected columns."""
    m = _create(tmp_path)
    cur = m._con.execute("PRAGMA table_info(files)")
    cols = {row[1] for row in cur.fetchall()}
    required = {
        "id", "device_id", "source_path", "source_size", "source_mtime",
        "content_hash", "dest_path", "captured_at", "backed_up_at", "status",
    }
    assert required <= cols, f"Missing columns: {required - cols}"


def test_schema_devices_columns(tmp_path: Path) -> None:
    """devices table must have udid and folder_name columns."""
    m = _create(tmp_path)
    cur = m._con.execute("PRAGMA table_info(devices)")
    cols = {row[1] for row in cur.fetchall()}
    assert "udid" in cols
    assert "folder_name" in cols


def test_schema_runs_columns(tmp_path: Path) -> None:
    """runs table must have the expected columns."""
    m = _create(tmp_path)
    cur = m._con.execute("PRAGMA table_info(runs)")
    cols = {row[1] for row in cur.fetchall()}
    required = {"id", "started_at", "ended_at", "copied", "skipped", "failed", "bytes"}
    assert required <= cols, f"Missing columns: {required - cols}"


# ---------------------------------------------------------------------------
# Upsert: retry updates the same row
# ---------------------------------------------------------------------------


def test_upsert_retry_updates_same_row(tmp_path: Path) -> None:
    """
    Upserting a failed row and then upserting again with ok status must
    update the same row (same id), not insert a new one.
    """
    m = _create(tmp_path)
    # First insert: failed row (nulls on hash/dest/captured_at per decision 13).
    kwargs_fail = _sample_file_kwargs(
        content_hash=None,
        dest_path=None,
        captured_at=None,
        status="failed",
    )
    m.upsert_file(**kwargs_fail)
    m._con.commit()

    cur = m._con.execute("SELECT id, status FROM files")
    rows = cur.fetchall()
    assert len(rows) == 1
    first_id = rows[0][0]
    assert rows[0][1] == "failed"

    # Second upsert: same key, now succeeded.
    kwargs_ok = _sample_file_kwargs(status="ok")
    m.upsert_file(**kwargs_ok)
    m._con.commit()

    cur = m._con.execute("SELECT id, status FROM files")
    rows = cur.fetchall()
    assert len(rows) == 1, "retry must update the same row, not insert a new one"
    assert rows[0][0] == first_id, "row id must be unchanged on retry"
    assert rows[0][1] == "ok"


# ---------------------------------------------------------------------------
# Unique key constraint
# ---------------------------------------------------------------------------


def test_unique_key_constraint(tmp_path: Path) -> None:
    """
    Inserting two rows with the same (device_id, source_path, source_size,
    source_mtime) via raw SQL must raise an IntegrityError.
    (The upsert path resolves this gracefully; this test validates the DB
    enforces the constraint at the SQL level.)
    """
    m = _create(tmp_path)
    sql = """
        INSERT INTO files
            (device_id, source_path, source_size, source_mtime,
             content_hash, dest_path, captured_at, backed_up_at, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    args = (
        "UDID-001", "/DCIM/IMG.HEIC", 1024, 1700000000,
        "hash1", "dst/IMG.HEIC", "2023-01-01T00:00:00", "2023-01-01T01:00:00", "ok",
    )
    m._con.execute(sql, args)
    m._con.commit()

    with pytest.raises(sqlite3.IntegrityError):
        m._con.execute(sql, args)
        m._con.commit()


# ---------------------------------------------------------------------------
# Integrity check: corrupt DB → ManifestCorrupt, DB not replaced
# ---------------------------------------------------------------------------


def test_integrity_check_raises_manifest_corrupt(tmp_path: Path) -> None:
    """
    Corrupting the SQLite file bytes must cause Manifest.open() to raise
    ManifestCorrupt.  The file must NOT be silently replaced or deleted.

    Strategy: overwrite the first 16 bytes (the SQLite magic header
    "SQLite format 3\\000") with garbage.  This makes sqlite3 raise a
    DatabaseError ("file is not a database") when any query is attempted,
    which our open() must translate to ManifestCorrupt without touching the
    file.
    """
    db_path = tmp_path / "manifest.sqlite"
    # Create a valid manifest first.
    m = _create(tmp_path)
    m._con.close()

    # Corrupt the SQLite magic header (first 16 bytes).
    data = bytearray(db_path.read_bytes())
    data[0:16] = b"NOT A SQLITE DB!"
    db_path.write_bytes(bytes(data))

    original_size = db_path.stat().st_size

    with pytest.raises(ManifestCorrupt):
        Manifest.open(db_path)

    # File must NOT have been replaced or deleted.
    assert db_path.exists(), "corrupt DB file must not be deleted"
    assert db_path.stat().st_size == original_size, (
        "corrupt DB file must not be replaced (size changed)"
    )


# ---------------------------------------------------------------------------
# Device folder: name clash → suffix; rename keeps folder
# ---------------------------------------------------------------------------


def test_device_folder_name_clash(tmp_path: Path) -> None:
    """
    Two different UDIDs whose cleaned display names collide must get distinct
    folder names.  The first keeps the clean name; the second gets a suffix.
    """
    m = _create(tmp_path)
    folder_a = m.get_device_folder("UDID-AAAA-0001", "Alice's iPhone")
    folder_b = m.get_device_folder("UDID-BBBB-0002", "Alice's iPhone")

    assert folder_a != folder_b, (
        "Two UDIDs with the same display name must get distinct folders"
    )
    # Both must be non-empty strings.
    assert folder_a and folder_b


def test_device_folder_rename_keeps_folder(tmp_path: Path) -> None:
    """
    Once a UDID has a folder, calling get_device_folder again with a
    different device name must return the same folder.
    """
    m = _create(tmp_path)
    folder_first = m.get_device_folder("UDID-001", "Alice's iPhone")
    folder_second = m.get_device_folder("UDID-001", "Alice's New iPhone 16")
    assert folder_first == folder_second, (
        "Renaming the phone must not change its backup folder"
    )


def test_device_folder_stable(tmp_path: Path) -> None:
    """Same UDID always returns the same folder, even across open/close."""
    db_path = tmp_path / "manifest.sqlite"
    m = _create(tmp_path)
    folder1 = m.get_device_folder("UDID-999", "Test Phone")
    m._con.close()

    m2 = Manifest.open(db_path)
    folder2 = m2.get_device_folder("UDID-999", "Test Phone")
    assert folder1 == folder2


# ---------------------------------------------------------------------------
# find_by_hash
# ---------------------------------------------------------------------------


def test_find_by_hash_returns_row(tmp_path: Path) -> None:
    """find_by_hash returns a row dict when the hash is present."""
    m = _create(tmp_path)
    m.upsert_file(**_sample_file_kwargs())
    m._con.commit()

    row = m.find_by_hash("abc123")
    assert row is not None
    assert row["content_hash"] == "abc123"


def test_find_by_hash_returns_none(tmp_path: Path) -> None:
    """find_by_hash returns None when the hash is absent."""
    m = _create(tmp_path)
    assert m.find_by_hash("nonexistent_hash") is None


# ---------------------------------------------------------------------------
# ok_keys_for_device
# ---------------------------------------------------------------------------


def test_ok_keys_for_device(tmp_path: Path) -> None:
    """ok_keys_for_device returns a set of (source_path, source_size, source_mtime)
    tuples for all ok-status rows for the given device."""
    m = _create(tmp_path)

    # Insert one ok and one failed row.
    m.upsert_file(**_sample_file_kwargs(
        source_path="/DCIM/IMG_0001.HEIC",
        status="ok",
    ))
    m.upsert_file(**_sample_file_kwargs(
        source_path="/DCIM/IMG_0002.HEIC",
        content_hash=None,
        dest_path=None,
        captured_at=None,
        status="failed",
    ))
    m._con.commit()

    keys = m.ok_keys_for_device("UDID-001")
    assert isinstance(keys, set)
    # Only the ok row should appear.
    assert len(keys) == 1
    key = next(iter(keys))
    # Key is a tuple of (source_path, source_size, source_mtime).
    assert "/DCIM/IMG_0001.HEIC" in key


# ---------------------------------------------------------------------------
# start_run / finish_run / last_run
# ---------------------------------------------------------------------------


def test_start_and_finish_run(tmp_path: Path) -> None:
    """start_run creates a run row; finish_run updates it."""
    m = _create(tmp_path)
    run_id = m.start_run(started_at="2023-11-14T10:00:00")
    assert isinstance(run_id, int)

    # Row should exist with no ended_at yet.
    cur = m._con.execute("SELECT ended_at, copied, failed FROM runs WHERE id=?", (run_id,))
    row = cur.fetchone()
    assert row is not None
    assert row[0] is None  # ended_at

    m.finish_run(run_id=run_id, ended_at="2023-11-14T12:00:00", copied=5, skipped=10, failed=1, bytes=204800)

    cur = m._con.execute("SELECT ended_at, copied, skipped, failed, bytes FROM runs WHERE id=?", (run_id,))
    row = cur.fetchone()
    assert row[0] == "2023-11-14T12:00:00"
    assert row[1] == 5
    assert row[2] == 10
    assert row[3] == 1
    assert row[4] == 204800


def test_last_run(tmp_path: Path) -> None:
    """last_run returns the most recently finished run."""
    m = _create(tmp_path)
    run1 = m.start_run(started_at="2023-11-14T10:00:00")
    m.finish_run(run_id=run1, ended_at="2023-11-14T10:30:00", copied=1, skipped=0, failed=0, bytes=100)

    run2 = m.start_run(started_at="2023-11-15T10:00:00")
    m.finish_run(run_id=run2, ended_at="2023-11-15T10:30:00", copied=2, skipped=1, failed=0, bytes=200)

    last = m.last_run()
    assert last is not None
    assert last["id"] == run2
    assert last["copied"] == 2


# ---------------------------------------------------------------------------
# Upsert failed row: nullable fields
# ---------------------------------------------------------------------------


def test_upsert_failed_nulls(tmp_path: Path) -> None:
    """Failed rows must accept NULL for hash, dest_path, and captured_at."""
    m = _create(tmp_path)
    m.upsert_file(**_sample_file_kwargs(
        content_hash=None,
        dest_path=None,
        captured_at=None,
        status="failed",
    ))
    m._con.commit()

    cur = m._con.execute("SELECT content_hash, dest_path, captured_at, status FROM files")
    row = cur.fetchone()
    assert row[0] is None
    assert row[1] is None
    assert row[2] is None
    assert row[3] == "failed"


# ---------------------------------------------------------------------------
# open() on non-existent path
# ---------------------------------------------------------------------------


def test_open_nonexistent_raises(tmp_path: Path) -> None:
    """Manifest.open() on a path that does not exist raises FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        Manifest.open(tmp_path / "does_not_exist.sqlite")


# ---------------------------------------------------------------------------
# create() then open()
# ---------------------------------------------------------------------------


def test_create_then_open(tmp_path: Path) -> None:
    """
    A manifest created with Manifest.create() can be reopened with
    Manifest.open() and returns the same schema.
    """
    db_path = tmp_path / "manifest.sqlite"
    m1 = Manifest.create(db_path)
    # Insert something so the DB is non-trivial.
    m1.upsert_file(**_sample_file_kwargs())
    m1._con.commit()
    m1._con.close()

    m2 = Manifest.open(db_path)
    cur = m2._con.execute("SELECT COUNT(*) FROM files")
    assert cur.fetchone()[0] == 1


# ---------------------------------------------------------------------------
# lookup_key
# ---------------------------------------------------------------------------


def test_lookup_key_found(tmp_path: Path) -> None:
    """lookup_key returns the row when the natural key exists."""
    m = _create(tmp_path)
    m.upsert_file(**_sample_file_kwargs())
    m._con.commit()

    row = m.lookup_key(
        device_id="UDID-001",
        source_path="/DCIM/100APPLE/IMG_0001.HEIC",
        source_size=1024,
        source_mtime=1700000000,
    )
    assert row is not None
    assert row["status"] == "ok"


def test_lookup_key_not_found(tmp_path: Path) -> None:
    """lookup_key returns None when the key does not exist."""
    m = _create(tmp_path)
    row = m.lookup_key(
        device_id="UDID-001",
        source_path="/DCIM/MISSING.HEIC",
        source_size=999,
        source_mtime=0,
    )
    assert row is None
