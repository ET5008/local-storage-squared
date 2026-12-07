# Build: local-storage-squared (iPhone to USB drive photo backup, Windows)

> Original build spec, copied verbatim. Where it conflicts with `docs/decisions.md`, the decisions file wins (it records later choices the owner made).

You are building a Windows desktop app that copies every photo and video from a USB-connected iPhone to a USB drive (flash drive or SATA SSD in a USB enclosure). It skips files already backed up and proves each copy matches the source. Work in milestones. Stop after each milestone, report results against its exit check, and wait for my go-ahead before starting the next.

## Hard rules

- Never write to or delete from the phone. No code path may call a write, delete or rename on the device.
- Every copied file is verified by hash before it counts as backed up.
- Don't guess on the open items listed at the bottom. Use the stated default and flag it in your milestone report.
- Keep the core usable as a CLI. The GUI calls the same API.
- Write tests alongside code. Unit tests must run without a phone by using a `FakeSource`.

## Environment

- Host: Windows 11 (default; still unconfirmed).
- Python 3.12, managed with `uv`. Project name `local-storage-squared`, import package `local_storage_squared` (Python packages cannot contain hyphens).
- Phone access: `pymobiledevice3` (AFC service) as the primary path. Windows Portable Devices (WPD/MTP) as the fallback.
- Requires Apple's device drivers (Apple Devices app or iTunes) on the PC. Detect at launch and tell the user how to install them if missing.
- Hashing: BLAKE3 (`blake3` package).
- Storage: SQLite via the standard library `sqlite3`.
- GUI (M3 only): PySide6. Packaging: PyInstaller single .exe.

## Scope

In: camera roll originals from DCIM (HEIC, JPEG, PNG, HEVC and H.264 MOV, Live Photo HEIC+MOV pairs). Target drives formatted exFAT or NTFS (FAT32 allowed only if no file exceeds 4 GB).

Out: macOS/Linux hosts, Android, Wi-Fi, restore to phone, deleting from phone, albums, favorites, edited renders, photo viewer, cloud sync, scheduling.

## Architecture

```
local_storage_squared/
  sources/base.py      PhotoSource protocol: device_id(), device_name(), list_files() -> iter[SourceFile], open(path) -> binary stream
  sources/afc.py       AfcSource (pymobiledevice3)
  sources/wpd.py       WpdSource (Windows Portable Devices)
  sources/fake.py      FakeSource for tests (in-memory or temp-dir backed, can inject failures)
  drive.py             DriveService: list removable volumes, filesystem type, free space, marker file
  manifest.py          SQLite manifest on the drive
  planner.py           Diff phone listing vs manifest; build to-do list and byte estimate
  copier.py            Worker pool: stream, hash, write .partial, flush, verify, rename, commit
  dates.py             Capture date from EXIF / QuickTime metadata, fallback to mtime
  report.py            Run summary + log file
  cli.py               `local-storage-squared backup --drive E:` and `local-storage-squared status --drive E:`
  gui/                 M3 only
tests/
```

`SourceFile` fields: `path`, `size`, `mtime`.

## Drive layout

```
E:\PhoneBackup\
  .local-storage-squared\marker.json          drive ID, created date, app version
  .local-storage-squared\manifest.sqlite
  .local-storage-squared\logs\YYYY-MM-DD_HHMM.log
  <DeviceName>\YYYY\YYYY-MM\IMG_1234.HEIC
  <DeviceName>\YYYY\YYYY-MM\IMG_1234.MOV
  <DeviceName>\Unknown-date\...
```

Capture date order: EXIF (photos) or QuickTime metadata (videos), then file mtime, then `Unknown-date`. Keep Live Photo pairs in the same folder.

## Manifest schema

Table `files`:

| Column | Type | Notes |
| --- | --- | --- |
| id | INTEGER PK | |
| device_id | TEXT | iPhone UDID |
| source_path | TEXT | e.g. /DCIM/105APPLE/IMG_1234.HEIC |
| source_size | INTEGER | bytes |
| source_mtime | INTEGER | unix seconds |
| content_hash | TEXT, indexed | BLAKE3 hex |
| dest_path | TEXT | relative to PhoneBackup |
| captured_at | TEXT | ISO 8601 |
| backed_up_at | TEXT | ISO 8601 |
| status | TEXT | `ok` or `failed` |

Unique key: `(device_id, source_path, source_size, source_mtime)`.

Table `runs`: id, started_at, ended_at, copied, skipped, failed, bytes.

Rules:
- Skip a file whose key exists with status `ok`.
- A new key whose hash already exists gets a manifest row pointing at the existing `dest_path`. Don't write a second copy.
- Same filename with different content: keep both and add a `_2`, `_3` suffix.

## Run flow

1. Detect the phone. Confirm it is unlocked and trusted. Read UDID and name.
2. Detect or pick the drive. Open the manifest, or create marker and manifest on first use. Delete stray `.partial` files from earlier runs.
3. Walk DCIM recursively and collect path, size, mtime.
4. Diff against the manifest to build the to-do list.
5. Pre-flight: block if free space < bytes to copy + 5%. Block FAT32 if any file > 4 GB. Count iCloud placeholders (files you can't read in full) and warn.
6. Copy with N workers (default 3, configurable): stream from the phone, hash in the same pass, write `name.partial`.
7. Flush and fsync, re-read the `.partial`, compare hashes, rename to the final name, insert the manifest row in one transaction. On mismatch, retry up to 3 times, then mark `failed`.
8. Write the run row, summary and log.

## Acceptance checks

| # | Feature | Passes when |
| --- | --- | --- |
| 1 | Device detection | Name, item count and total size show within 10 s of plug-in. Locked or untrusted phone gives a message that names the fix |
| 2 | Drive selection | Lists removable drives with filesystem and free space. Recognizes a known drive by its marker file |
| 3 | Pre-flight | Shows bytes to copy. Blocks on low space and FAT32 limits. Warns with a placeholder count |
| 4 | Incremental | Rerun with no new photos copies 0 files in under 60 s at 50,000 items (test with FakeSource) |
| 5 | Copy and verify | Follows step 7 exactly. A corrupted write is caught and retried |
| 6 | Dedup | Identical content is never stored twice. Name clash with different content keeps both |
| 7 | Resume | Killing the process at any step, then rerunning, ends with no duplicate, missing or corrupt file |
| 8 | Report | Prints copied, skipped, failed, bytes, duration. Writes a log to the drive |
| 9 | Phone safety | No write or delete calls to the device exist anywhere in the code (add a test that greps for them in `sources/`) |

## Edge cases (each needs a test, FakeSource where possible)

- Phone disconnects or locks mid-run: pause, prompt "Reconnect and unlock", resume from manifest.
- Drive pulled mid-run: stop. Next run cleans `.partial` files and continues.
- Drive fills mid-run: stop cleanly and report what remains.
- Two iPhones on one drive: separate device folders by UDID, shared hash index.
- Missing capture date: mtime, then `Unknown-date`.
- AFC fails to connect: switch to WpdSource automatically and log the switch.

## Milestones

**M0 Spike.** Write a throwaway script that reads a 10 GB sample from the phone through AFC and through WPD. Report MB/s for each, the best worker count, and whether the iPhone setting "Transfer to Mac or PC: Keep Originals" changes what AFC returns. I'll run it on my machine with the phone connected, so give me exact commands.
Exit check: primary read path chosen, backed by measured numbers.

**M1 CLI core.** PhotoSource protocol, AfcSource, FakeSource, manifest, copier with verify, report, `local-storage-squared backup`.
Exit check: features 1, 5, 8, 9 pass. Unit tests green.

**M2 Robustness.** Planner incremental logic, dedup, resume, pre-flight, WpdSource fallback, all edge cases.
Exit check: features 2, 3, 4, 6, 7 pass. Every edge case has a passing test.

**M3 App.** PySide6 window: device card, drive picker, Back up button, progress bar, end report. PyInstaller .exe.
Exit check: a clean Windows 11 machine runs a full backup from the .exe with no terminal.

## Open items (use the default, flag in your report)

- Host OS: default Windows 11.
- Library size: design for up to 200 GB, 50,000 items.
- Distribution: personal use for now. Before anything ships to others, check pymobiledevice3's license and tell me what it requires.
- Delete-from-phone: not in scope. Don't build hooks for it.
- Where edited photo renders live, and whether AFC exposes them: investigate in M0 and report only. Don't build anything for it.
