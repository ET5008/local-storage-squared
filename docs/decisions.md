# Decisions (these override `docs/spec.md` where they conflict)

## Owner overrides

| Date | Decision |
| --- | --- |
| 2026-11-29 | **M3 is a local web page, not PySide6 or a PyInstaller .exe.** It's for personal local use only. Do not add PySide6 or PyInstaller. |
| 2026-12-06 | **The M3 UI is React** (Vite + TypeScript) in `web/`, served by a FastAPI server in `local_storage_squared/server/` that calls the same core API as the CLI. |
| 2026-12-06 | **The overnight run waives the milestone gates:** it goes M1 → M2 → M3 without stopping and writes `docs/reports/M1.md`, `M2.md` and `M3.md` plus `OVERNIGHT.md`. |
| 2026-12-06 | **Fakes only overnight.** No agent touches the phone or a real drive. Anything that needs hardware is marked UNVERIFIED and goes on the morning checklist. |
| 2026-12-06 | **The primary read path is AFC.** M0 is incomplete: AFC listing was measured, but there is no WPD data and no speed test. WPD is built as the fallback and flagged unverified. |
| 2026-12-07 | **Overnight decision:** Lane B (React, `web/`) is developed on `overnight-build` in the main tree, not in a `../lss-web`/`overnight-web` worktree, because this run's sandbox cannot commit inside the worktree (`cd`/`git -C` blocked). I1's merge becomes a no-op. Does not change any runtime behaviour, the API contract, or the hard rules. |

### M3 web safeguards (accepted with the web-UI decision)
- Listen on `127.0.0.1` only.
- Reject requests whose `Host` isn't `127.0.0.1:<port>` or `localhost:<port>`. Reject state-changing requests whose `Origin` doesn't match.
- Require a secret token. The launcher opens `/?token=…`; the server sets an HttpOnly, SameSite=Strict cookie and redirects to `/`. Every `/api` route requires the cookie.
- Allow one backup at a time (`409` otherwise).
- **M3 exit check (replaces the .exe check):** after one-time setup (`uv sync`, `npm ci`, `npm run build`), double-clicking `launch.cmd` opens the page, and a full backup completes with no typed commands.

## M0 findings that affect the build
- AFC lists the library of about 10,000 files in about 6 s at 16 or 64 concurrent requests, against 34 s with one at a time. Listing must use concurrency of about 16.
- DCIM has `.AAE` sidecar files and no `IMG_E*` files. Edited renders live in `/PhotoData/Mutations/...`, which AFC can read. **They are out of scope: don't copy them.** Report the `.AAE` count as skipped.
- Extensions seen in DCIM: `.heic .jpg .jpeg .png .gif .mov .mp4 .aae`.
- `spike/m0_benchmark.py` (`afc_walk`, `afc_read`, `lockdown_session`) and `spike/wpd_com.py` are working reference code for the sources. Copy and adapt them; don't import from `spike/`.

## Spec-gap defaults (accepted 2026-11-29; cite them by number in milestone reports)
1. **Re-read must test the drive:** after `fsync`, re-read with OS caching turned off (`FILE_FLAG_NO_BUFFERING` on Windows, with sector-aligned buffers; fall back to a normal read where unsupported, and log it). Also check that the byte count equals `source_size`.
2. **Rename and DB insert aren't atomic:** if a file at the target name, or a suffixed version of it, has the same hash, adopt it instead of writing a `_2` duplicate.
3. **Workers can collide:** use unique partial names in `.local-storage-squared\staging\`. Dedup, naming, rename and commit are one step under a lock. Staging is needed because the date folder isn't known until the file has been read.
4. **WPD fallback and the skip key:** WPD paths, timestamps and device ID may differ from AFC's. Fall back only on connection or service failures, never when the phone is locked or untrusted. Dedup by hash prevents second copies even if keys differ. Flag as unverified.
5. **iCloud placeholders:** pre-flight counts zero-size files; the copy step counts short reads; the report says completeness isn't guaranteed while Optimize iPhone Storage is on.
6. **Extensions:** copy HEIC, HEIF, JPG, JPEG, PNG, GIF, DNG, MOV and MP4 (case-insensitive). Report counts of every extension skipped.
7. **A skipped file may be missing on the drive:** check that it exists at the right size using directory scans (not one stat per file), and copy it again if not. It must still meet the 60 s target.
8. **Live Photos:** pair by source folder and base name, use the photo's date for both, and give both the same suffix. If one half is a duplicate, its manifest row points to the stored copy, even in another folder.
9. **Drives:** find drives by USB bus type, so SATA SSD enclosures that report as fixed disks are included. Never allow the system drive.
10. **Feature 1:** add a `device` command, which starts the 10 s timer.
11. **M1 includes** dates, the drive marker, safe naming and skip-by-key. Full dedup, the planner and pre-flight are M2.
12. **Device folders:** a `devices` table maps each UDID to a fixed, cleaned folder name, with a short UDID suffix on a name clash. Renaming the phone keeps its folder. A file already stored from another phone isn't copied again.
13. **Manifest:** hash, destination and date may be NULL on failed rows; retries update the same row. The run row is created at the start. Duplicates count as skipped there and are listed separately in the report.
14. **DB safety:** rollback journal with `synchronous=FULL`. If `PRAGMA integrity_check` fails, stop and explain. Never silently replace the manifest.
15. **Edited renders:** leave out `IMG_E####`; report the count. If one has no original, include it.
16. **Drivers:** keep the "install Apple Devices" prompt (detect the Apple Mobile Device service).

Open items stay at their defaults: Windows 11, up to 200 GB and 50,000 items, personal use, no delete-from-phone hooks. pymobiledevice3 is GPL-3.0-or-later: fine for personal use, and must be raised before distribution.
