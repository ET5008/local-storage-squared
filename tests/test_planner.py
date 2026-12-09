"""
Tests for local_storage_squared/planner.py (A10 — Planner + incremental +
missing-file recheck).

Decisions exercised
-------------------
Decision 6 (extensions):
  test_extension_filter_keeps_copyable_drops_others
      Only HEIC/HEIF/JPG/JPEG/PNG/GIF/DNG/MOV/MP4 are kept (case-insensitive);
      every other file is dropped and counted per extension (incl. .AAE).

Decision 15 (edited renders):
  test_edited_render_skipped_when_original_present
      IMG_E1234.HEIC is left out when IMG_1234.HEIC exists in the same folder.
  test_edited_render_kept_when_no_original
      IMG_E9999.HEIC with no IMG_9999.HEIC is copied.

Skip-by-key + decision 7 (missing / wrong-size recheck):
  test_skip_by_key_when_dest_present_right_size
      A file matching an ok row whose dest exists at the right size is skipped.
  test_recopy_when_dest_missing
      A matching file whose dest file was deleted is re-added to to_copy.
  test_recopy_when_dest_wrong_size
      A matching file whose dest file is the wrong size is re-added to to_copy.
  test_bytes_estimate_and_skip_count
      bytes_estimate sums to_copy sizes; skip_count counts confirmed skips.

Feature 4 (speed), parameterised default 5k / slow 50k:
  test_rerun_plans_zero_copies_fast[5000]       (default suite)
  test_rerun_plans_zero_copies_fast[50000]      (@pytest.mark.slow)
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from local_storage_squared import copier
from local_storage_squared.drive import BackupRoot
from local_storage_squared.manifest import Manifest
from local_storage_squared.planner import COPY_EXTENSIONS, plan
from local_storage_squared.sources.base import SourceFile
from local_storage_squared.sources.fake import FakeSource


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _setup(tmp_path: Path) -> tuple[BackupRoot, Manifest]:
    root = BackupRoot(tmp_path / "drive")
    root.ensure()
    manifest = Manifest.create(root.manifest_path)
    return root, manifest


def _ok_row(
    manifest: Manifest,
    *,
    device_id: str,
    sf: SourceFile,
    dest_path: str,
) -> None:
    """Insert an ``ok`` manifest row for *sf* and commit."""
    manifest.upsert_file(
        device_id=device_id,
        source_path=sf.path,
        source_size=sf.size,
        source_mtime=int(sf.mtime),
        content_hash="deadbeef",
        dest_path=dest_path,
        captured_at=None,
        backed_up_at="2026-01-01T00:00:00+00:00",
        status="ok",
    )
    manifest._con.commit()


def _write_dest(root: BackupRoot, dest_rel: str, size: int) -> None:
    """Create a destination file of *size* bytes under PhoneBackup."""
    abs_path = root.backup_dir / dest_rel
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_bytes(b"\0" * size)


# ---------------------------------------------------------------------------
# Decision 6 — extensions
# ---------------------------------------------------------------------------


def test_extension_filter_keeps_copyable_drops_others(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    device_id = "DEV1"
    files = [
        SourceFile("/DCIM/100APPLE/IMG_0001.HEIC", 10, 1_700_000_000.0),
        SourceFile("/DCIM/100APPLE/IMG_0001.MOV", 20, 1_700_000_000.0),
        SourceFile("/DCIM/100APPLE/IMG_0002.jpg", 30, 1_700_000_000.0),  # lower
        SourceFile("/DCIM/100APPLE/IMG_0001.AAE", 15, 1_700_000_000.0),  # skip
        SourceFile("/DCIM/100APPLE/IMG_0003.txt", 5, 1_700_000_000.0),   # skip
        SourceFile("/DCIM/100APPLE/README", 5, 1_700_000_000.0),         # no ext
    ]
    result = plan(
        source_files=files,
        manifest=manifest,
        device_id=device_id,
        backup_root=root,
    )
    kept = {sf.path for sf in result.to_copy}
    assert kept == {
        "/DCIM/100APPLE/IMG_0001.HEIC",
        "/DCIM/100APPLE/IMG_0001.MOV",
        "/DCIM/100APPLE/IMG_0002.jpg",
    }
    assert result.skipped_ext_counts == {"aae": 1, "txt": 1, "": 1}
    assert result.bytes_estimate == 10 + 20 + 30


def test_all_copy_extensions_are_lowercase_no_dot() -> None:
    # Guards decision 6's set shape (used by _ext_of comparison).
    for ext in COPY_EXTENSIONS:
        assert ext == ext.lower()
        assert not ext.startswith(".")


# ---------------------------------------------------------------------------
# Decision 15 — edited renders
# ---------------------------------------------------------------------------


def test_edited_render_skipped_when_original_present(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    files = [
        SourceFile("/DCIM/100APPLE/IMG_1234.HEIC", 10, 1_700_000_000.0),
        SourceFile("/DCIM/100APPLE/IMG_E1234.HEIC", 11, 1_700_000_000.0),
    ]
    result = plan(
        source_files=files,
        manifest=manifest,
        device_id="DEV1",
        backup_root=root,
    )
    kept = {sf.path for sf in result.to_copy}
    assert kept == {"/DCIM/100APPLE/IMG_1234.HEIC"}
    assert result.skipped_edited_renders == 1
    # An edited render is NOT also tallied as a skipped extension.
    assert result.skipped_ext_counts == {}


def test_edited_render_kept_when_no_original(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    files = [
        SourceFile("/DCIM/100APPLE/IMG_E9999.HEIC", 11, 1_700_000_000.0),
    ]
    result = plan(
        source_files=files,
        manifest=manifest,
        device_id="DEV1",
        backup_root=root,
    )
    kept = {sf.path for sf in result.to_copy}
    assert kept == {"/DCIM/100APPLE/IMG_E9999.HEIC"}
    assert result.skipped_edited_renders == 0


# ---------------------------------------------------------------------------
# Skip-by-key + decision 7
# ---------------------------------------------------------------------------


def test_skip_by_key_when_dest_present_right_size(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    device_id = "DEV1"
    sf = SourceFile("/DCIM/100APPLE/IMG_0001.HEIC", 42, 1_700_000_000.0)
    dest_rel = "Phone/2023/2023-11/IMG_0001.HEIC"
    _ok_row(manifest, device_id=device_id, sf=sf, dest_path=dest_rel)
    _write_dest(root, dest_rel, 42)

    result = plan(
        source_files=[sf],
        manifest=manifest,
        device_id=device_id,
        backup_root=root,
    )
    assert result.to_copy == []
    assert result.skip_count == 1
    assert result.recopied_missing == 0
    assert result.bytes_estimate == 0


def test_recopy_when_dest_missing(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    device_id = "DEV1"
    sf = SourceFile("/DCIM/100APPLE/IMG_0001.HEIC", 42, 1_700_000_000.0)
    dest_rel = "Phone/2023/2023-11/IMG_0001.HEIC"
    _ok_row(manifest, device_id=device_id, sf=sf, dest_path=dest_rel)
    # Note: the dest file is never written — it is "missing".

    result = plan(
        source_files=[sf],
        manifest=manifest,
        device_id=device_id,
        backup_root=root,
    )
    assert [s.path for s in result.to_copy] == [sf.path]
    assert result.skip_count == 0
    assert result.recopied_missing == 1
    assert result.bytes_estimate == 42


def test_recopy_when_dest_wrong_size(tmp_path: Path) -> None:
    root, manifest = _setup(tmp_path)
    device_id = "DEV1"
    sf = SourceFile("/DCIM/100APPLE/IMG_0001.HEIC", 42, 1_700_000_000.0)
    dest_rel = "Phone/2023/2023-11/IMG_0001.HEIC"
    _ok_row(manifest, device_id=device_id, sf=sf, dest_path=dest_rel)
    _write_dest(root, dest_rel, 7)  # wrong size

    result = plan(
        source_files=[sf],
        manifest=manifest,
        device_id=device_id,
        backup_root=root,
    )
    assert [s.path for s in result.to_copy] == [sf.path]
    assert result.skip_count == 0
    assert result.recopied_missing == 1


def test_one_scandir_per_folder(tmp_path: Path, monkeypatch) -> None:
    """Decision 7 must scandir each dest folder once, not stat per file."""
    root, manifest = _setup(tmp_path)
    device_id = "DEV1"
    folder = "Phone/2023/2023-11"
    files = []
    for i in range(1, 6):
        sf = SourceFile(f"/DCIM/100APPLE/IMG_{i:04d}.HEIC", 10, 1_700_000_000.0)
        files.append(sf)
        dest_rel = f"{folder}/IMG_{i:04d}.HEIC"
        _ok_row(manifest, device_id=device_id, sf=sf, dest_path=dest_rel)
        _write_dest(root, dest_rel, 10)

    calls = {"n": 0}
    real_scandir = os.scandir

    def counting_scandir(path):
        calls["n"] += 1
        return real_scandir(path)

    monkeypatch.setattr(
        "local_storage_squared.planner.os.scandir", counting_scandir
    )
    result = plan(
        source_files=files,
        manifest=manifest,
        device_id=device_id,
        backup_root=root,
    )
    assert result.skip_count == 5
    # Five files share one destination folder -> exactly one scandir.
    assert calls["n"] == 1


# ---------------------------------------------------------------------------
# Feature 4 — 50k rerun plans 0 copies under 60 s (default 5k, slow 50k)
# ---------------------------------------------------------------------------


def _simulate_first_backup(
    root: BackupRoot, manifest: Manifest, src: FakeSource
) -> None:
    """Reproduce the on-drive + manifest state of a completed first backup
    cheaply, without running the full hash/verify/re-read copier.

    The real copier takes ~28 ms/file (fsync + unbuffered re-read + a second
    source re-read), which is fine for a handful of files but far too slow to
    stand up a 50,000-item library inside a test. Feature 4's target is on the
    *rerun plan* speed, not the first-backup build, so we materialise the same
    result the copier would: one destination file at the copier's planned path
    and one ``ok`` manifest row per source file. We reuse the copier's own
    ``_planned_dest_path`` so the planner's decision-7 recheck sees exactly the
    layout it would in production, and suffix on name clashes like the copier.
    """
    device_id = src.device_id()
    device_folder = manifest.get_device_folder(device_id, src.device_name())
    all_files = list(src.list_files())
    present = {sf.path for sf in all_files}
    taken: set[str] = set()
    made_dirs: set[Path] = set()
    for sf in all_files:
        # Only files the planner would actually copy end up with ok rows.
        ext = sf.path.rsplit(".", 1)[-1].lower() if "." in sf.path else ""
        if ext not in COPY_EXTENSIONS:
            continue
        # Decision 15: edited renders with an original present are not copied.
        name = sf.path.rsplit("/", 1)[-1]
        if name.upper().startswith("IMG_E"):
            folder_src = sf.path.rsplit("/", 1)[0]
            original = f"{folder_src}/{name[:4] + name[5:]}"
            if original in present:
                continue
        base_rel = copier._planned_dest_path(root, device_folder, sf)
        folder, stem, suffix = copier._split_name(base_rel)
        n = 1
        rel = copier._suffixed(folder, stem, suffix, n)
        while rel in taken:
            n += 1
            rel = copier._suffixed(folder, stem, suffix, n)
        taken.add(rel)
        dest_abs = root.backup_dir / rel
        if dest_abs.parent not in made_dirs:
            dest_abs.parent.mkdir(parents=True, exist_ok=True)
            made_dirs.add(dest_abs.parent)
        # truncate() sets the logical size without writing the bytes, so the
        # decision-7 scandir sees the right st_size at a fraction of the cost
        # of writing real content (the planner only reads sizes, never bytes).
        with open(dest_abs, "wb") as fh:
            fh.truncate(sf.size)
        manifest.upsert_file(
            device_id=device_id,
            source_path=sf.path,
            source_size=sf.size,
            source_mtime=int(sf.mtime),
            content_hash=f"h{hash(sf.path) & 0xFFFFFFFF:08x}",
            dest_path=rel,
            captured_at=None,
            backed_up_at="2026-01-01T00:00:00+00:00",
            status="ok",
        )
    manifest._con.commit()


def _populate_fast_library(src: FakeSource, n: int) -> None:
    """Fill *src* with *n* files cheaply (tiny content), realistic structure.

    ``make_library`` builds every file's bytes with a per-byte Python LCG loop
    (hundreds of millions of iterations at 50k), which dominates the runtime
    and has nothing to do with what the planner measures. The planner only ever
    reads paths, sizes and mtimes — never content — so here we spread *n* files
    across ten ``/DCIM/NNNAPPLE`` folders with a realistic extension mix (HEIC +
    MOV Live-Photo pairs, the odd .AAE sidecar, and ~1/11 IMG_E edited renders)
    using 1-byte content. This exercises the extension filter, the edited-render
    rule and the per-folder scandir recheck at full scale, fast.
    """
    content = b"x"
    for i in range(1, n + 1):
        folder = f"/DCIM/{100 + (i % 10)}APPLE"
        prefix = "IMG_E" if i % 11 == 0 else "IMG_"
        base = f"{prefix}{i:05d}"
        mtime = 1_700_000_000.0 + i
        src.add_file(f"{folder}/{base}.HEIC", content, mtime=mtime)
        src.add_file(f"{folder}/{base}.MOV", content, mtime=mtime)
        if i % 5 == 0:
            src.add_file(f"{folder}/{base}.AAE", content, mtime=mtime)


@pytest.mark.parametrize(
    "n",
    [
        5_000,
        pytest.param(50_000, marks=pytest.mark.slow),
    ],
)
def test_rerun_plans_zero_copies_fast(tmp_path: Path, n: int) -> None:
    root, manifest = _setup(tmp_path)
    src = FakeSource()
    _populate_fast_library(src, n)

    # Stand up the state a completed first backup would leave (see helper).
    _simulate_first_backup(root, manifest, src)

    device_id = src.device_id()
    files = list(src.list_files())

    # Rerun: the plan must have nothing to copy, computed fast.
    t0 = time.monotonic()
    result = plan(
        source_files=files,
        manifest=manifest,
        device_id=device_id,
        backup_root=root,
    )
    elapsed = time.monotonic() - t0

    assert result.to_copy == [], (
        f"expected 0 files to copy on rerun, got {len(result.to_copy)}"
    )
    assert result.recopied_missing == 0
    assert elapsed < 60.0, f"plan took {elapsed:.2f}s (>= 60s) for n={n}"
