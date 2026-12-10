"""
planner: turn (source listing × manifest) into a to-do list.

The planner is a *pure read* step (spec run-flow steps 3-5, M2 shape). It never
copies, renames, hashes or writes anything — it produces a :class:`Plan` that
``core.run_backup`` feeds to the copier. All backup logic (hash + verify +
dedup + rename + commit) stays in :mod:`local_storage_squared.copier`.

What it does
------------
1. **Extension filter (decision 6).** Copy only HEIC, HEIF, JPG, JPEG, PNG,
   GIF, DNG, MOV and MP4 (case-insensitive). Every other file is skipped and
   counted per extension in ``skipped_ext_counts`` (keyed by the lower-case
   extension *without* the dot; a file with no extension is counted under the
   empty string ``""``).
2. **Edited renders (decision 15).** An ``IMG_E####`` file is an edited render
   and is left out *when its original ``IMG_####`` exists in the same source
   folder*; if no original exists it is kept. Skipped edited renders are
   counted in ``skipped_edited_renders`` (they are NOT also added to
   ``skipped_ext_counts`` — an edited render is skipped for being an edited
   render, not for its extension).
3. **Skip-by-key (spec step 4).** A source file whose
   ``(source_path, size, int(mtime))`` matches an ``ok`` manifest row for this
   device is a skip candidate. The full ``ok`` key set is loaded once
   (``Manifest.ok_keys_for_device``) so this is O(1) per file, not a query per
   file — this is what meets the 50k / 60 s target (feature 4).
4. **Missing / wrong-size recheck (decision 7).** A skip candidate is only
   really skipped if its destination file still exists at the right size. The
   check is done with ONE ``os.scandir`` per destination folder (names + sizes
   in a single pass), never a ``stat`` per file. A candidate whose dest file is
   missing, or whose on-disk size != the manifest ``source_size``, is re-added
   to the to-do list so the copier re-copies it.

Efficiency
----------
The recheck is O(destination folders + files in those folders), not
O(files × db-query). We load the ``ok`` rows once, build a name→size map once
per destination folder via ``scandir``, then do dict lookups.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path
from typing import Any

from local_storage_squared.drive import BackupRoot
from local_storage_squared.manifest import Manifest
from local_storage_squared.sources.base import SourceFile

# ---------------------------------------------------------------------------
# Copy-able extensions (decision 6)
# ---------------------------------------------------------------------------

# Lower-case, without the leading dot. Case-insensitive match (decision 6).
COPY_EXTENSIONS: frozenset[str] = frozenset(
    {"heic", "heif", "jpg", "jpeg", "png", "gif", "dng", "mov", "mp4"}
)


# ---------------------------------------------------------------------------
# Plan result
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Plan:
    """The output of :func:`plan` — a to-do list plus the counts for the report.

    Attributes
    ----------
    to_copy
        The ``SourceFile`` objects the copier should process, in listing order
        (must-copy files first, then decision-7 re-copies).
    bytes_estimate
        Sum of ``size`` over ``to_copy`` (the copy byte estimate).
    skip_count
        How many source files were skipped by key *and confirmed present at the
        right size on the drive* (decision 7). A skip candidate whose dest was
        missing / wrong-size is NOT counted here — it is in ``to_copy``.
    skipped_ext_counts
        ``ext -> count`` for files dropped by the extension filter (decision 6).
        The key is the lower-case extension without a dot; no-extension files
        are counted under ``""``.
    skipped_edited_renders
        How many ``IMG_E####`` edited renders were left out because their
        original exists (decision 15).
    recopied_missing
        How many skip-by-key candidates were re-added to ``to_copy`` because
        their destination file was missing or the wrong size (decision 7).
    """

    to_copy: list[SourceFile]
    bytes_estimate: int
    skip_count: int
    skipped_ext_counts: dict[str, int]
    skipped_edited_renders: int
    recopied_missing: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _basename(path: str) -> str:
    """Return the final path component of a ``/``- or ``\\``-separated path."""
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _ext_of(path: str) -> str:
    """Return the lower-case extension (no dot) of *path*, ``""`` if none."""
    name = _basename(path)
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def _folder_of(path: str) -> str:
    """Return the folder part of a source path (``""`` if top-level)."""
    norm = path.replace("\\", "/")
    head, sep, _ = norm.rpartition("/")
    return head if sep else ""


def _edited_original_name(name: str) -> str | None:
    """If *name* is an ``IMG_E####`` edited render, return the original name.

    e.g. ``IMG_E1234.HEIC`` -> ``IMG_1234.HEIC``. Returns ``None`` when *name*
    is not an ``IMG_E`` render (case-insensitive on the ``IMG_E`` prefix). The
    casing of the remainder is preserved so the sibling lookup matches exactly.
    """
    if not name.upper().startswith("IMG_E"):
        return None
    # Drop the single 'E' right after the 'IMG_' prefix to recover the original.
    return name[:4] + name[5:]


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------


def plan(
    *,
    source_files: list[SourceFile],
    manifest: Manifest,
    device_id: str,
    backup_root: BackupRoot,
) -> Plan:
    """Build the backup plan for *source_files* against *manifest*.

    See the module docstring for the full algorithm. This function performs no
    copies and no writes; the only I/O it does is a single ``os.scandir`` per
    destination folder for the decision-7 recheck.
    """
    # Every source path present this run — decision 15 uses this to tell
    # whether an edited render has an original to defer to.
    present_paths = {sf.path for sf in source_files}

    ok_keys = manifest.ok_keys_for_device(device_id)
    # dest_path + stored size for every ok row, for the decision-7 recheck.
    ok_rows = manifest.ok_rows_for_device(device_id)

    # First pass: apply the extension filter (6) and edited-render rule (15),
    # splitting the rest into skip candidates (match an ok key) vs. must-copy.
    skipped_ext_counts: dict[str, int] = {}
    skipped_edited_renders = 0

    skip_candidates: list[SourceFile] = []
    must_copy: list[SourceFile] = []

    for sf in source_files:
        ext = _ext_of(sf.path)
        if ext not in COPY_EXTENSIONS:
            skipped_ext_counts[ext] = skipped_ext_counts.get(ext, 0) + 1
            continue

        # Decision 15: drop IMG_E#### renders whose original is present.
        name = _basename(sf.path)
        original = _edited_original_name(name)
        if original is not None:
            folder = _folder_of(sf.path)
            original_path = f"{folder}/{original}" if folder else original
            if original_path in present_paths:
                skipped_edited_renders += 1
                continue

        key = (sf.path, sf.size, int(sf.mtime))
        if key in ok_keys:
            skip_candidates.append(sf)
        else:
            must_copy.append(sf)

    # Decision 7: confirm each skip candidate is still on the drive at the right
    # size, using one scandir per destination folder.
    confirmed_skips, recopy = _recheck_destinations(
        skip_candidates=skip_candidates,
        ok_rows=ok_rows,
        backup_root=backup_root,
    )

    to_copy = must_copy + recopy
    return Plan(
        to_copy=to_copy,
        bytes_estimate=sum(sf.size for sf in to_copy),
        skip_count=confirmed_skips,
        skipped_ext_counts=skipped_ext_counts,
        skipped_edited_renders=skipped_edited_renders,
        recopied_missing=len(recopy),
    )


# ---------------------------------------------------------------------------
# Decision 7 — missing / wrong-size recheck via one scandir per folder
# ---------------------------------------------------------------------------


def _recheck_destinations(
    *,
    skip_candidates: list[SourceFile],
    ok_rows: dict[tuple[str, int, int], dict[str, Any]],
    backup_root: BackupRoot,
) -> tuple[int, list[SourceFile]]:
    """Return ``(confirmed_skip_count, files_to_recopy)`` for *skip_candidates*.

    For each candidate we look up its ``ok`` row to get the stored
    ``dest_path`` (relative to ``PhoneBackup``) and the expected size. We group
    candidates by destination folder, ``scandir`` each folder exactly once to
    build a ``name -> size`` map, then compare. A candidate whose dest file is
    missing, or whose on-disk size differs from the stored ``source_size``, is
    returned in the recopy list; the rest count as confirmed skips.

    A candidate whose ``ok`` row has a NULL/empty ``dest_path`` (should not
    happen for an ``ok`` row, but we are defensive) is treated as a recopy.
    """
    backup_dir = backup_root.backup_dir

    # Group candidates by their destination folder (absolute), remembering the
    # expected (dest file name, expected size) for each.
    #   folder_abs -> list[(candidate, dest_name, expected_size)]
    by_folder: dict[Path, list[tuple[SourceFile, str, int]]] = {}
    recopy: list[SourceFile] = []

    for sf in skip_candidates:
        row = ok_rows.get((sf.path, sf.size, int(sf.mtime)))
        dest_rel = row.get("dest_path") if row is not None else None
        if not isinstance(dest_rel, str) or not dest_rel:
            # No usable destination recorded — re-copy to be safe.
            recopy.append(sf)
            continue
        dest_abs = backup_dir / dest_rel
        expected_size = int(row["source_size"])  # type: ignore[index]
        by_folder.setdefault(dest_abs.parent, []).append(
            (sf, dest_abs.name, expected_size)
        )

    confirmed = 0
    # One scandir per folder: build name -> size once, then compare.
    for folder_abs, entries in by_folder.items():
        name_to_size = _scan_folder_sizes(folder_abs)
        for sf, dest_name, expected_size in entries:
            on_disk = name_to_size.get(dest_name)
            if on_disk is None or on_disk != expected_size:
                recopy.append(sf)
            else:
                confirmed += 1

    return confirmed, recopy


def _scan_folder_sizes(folder: Path) -> dict[str, int]:
    """Return ``name -> size`` for every file in *folder* via one ``os.scandir``.

    A missing folder yields an empty map (so all its candidates are re-copied).
    ``DirEntry.stat()`` is served from the directory scan itself on Windows, so
    this stays a single directory pass, not a ``stat`` syscall per file.
    """
    sizes: dict[str, int] = {}
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if entry.is_file():
                    try:
                        sizes[entry.name] = entry.stat().st_size
                    except OSError:
                        # Unreadable entry — leave it out so its candidate (if
                        # any) is treated as missing and re-copied.
                        pass
    except (FileNotFoundError, NotADirectoryError):
        return {}
    return sizes
