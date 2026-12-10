# Overnight task list

Read first, every time: `docs/spec.md` (the original spec), `docs/decisions.md` (overrides and gap defaults 1–16, which win), and `docs/api-contract.md` (for S*, U* and I* tasks).

Conventions for every task:
- Package `local_storage_squared/` at the repo root (flat layout); tests in `tests/` mirroring the module names. Python 3.12, type hints, no new runtime dependencies beyond those listed in A0 without recording why in the task's commit message.
- **Test-first.** Write the failing test, see it fail, implement, see it pass. Python tests run with `uv run pytest -q`; they must not need a phone, a real drive or network. Tests that would need hardware get `@pytest.mark.hardware` (skipped by default) and a line in the milestone report.
- Real filesystem work happens only under pytest's `tmp_path`. Nothing enumerates real volumes and then writes to them.
- Done = the task's acceptance criteria pass, the **whole** suite passes, and the reviewer approves.
- Commit message: `<task id>: <summary>`, ending with the trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

Lanes: **A** = Python core and server, in the main tree on branch `overnight-build`. **B** = React app in `web/`, in the worktree `../lss-web` on branch `overnight-web`. B tasks may start as soon as A0 is committed. **I** = integration, after both lanes.

---

## Setup

### A0 — Project skeleton  (deps: none)
- `pyproject.toml`: add the runtime deps `exifread`, `fastapi`, `uvicorn[standard]` and `pydantic`, and the dev group `pytest`, `pytest-timeout`, `httpx`. Add a console script `local-storage-squared = "local_storage_squared.cli:main"`. Set `[tool.uv] package = true` with a hatchling build backend, so the script installs.
- `[tool.pytest.ini_options]`: `testpaths = ["tests"]`, the markers `hardware` and `slow`, `addopts = "-m 'not hardware'"`, `timeout = 120`.
- Empty modules for every file in the spec's architecture (minus `gui/`), plus `local_storage_squared/server/__init__.py` and `local_storage_squared/events.py`.
- `.gitignore`: add `web/node_modules/`, `web/dist/`, `web/test-results/`, `web/playwright-report/` and `overnight/logs/`.
- **Accept:** `uv sync` and `uv run pytest -q` (0 tests is OK) succeed, and `uv run local-storage-squared --help` exits 0.

### A1 — Phone-safety test (feature 9)  (deps: A0)
- `tests/test_phone_safety.py`: parse every `.py` file under `local_storage_squared/sources/` with `ast`. Fail on:
  - any call or attribute whose name matches the AFC/lockdown/WPD mutation set (`rm`, `rm_single`, `rename`, `mkdir`, `makedirs`, `set_file_contents`, `push`, `link`, `symlink`, `truncate`, `set_file_time`, `Delete`, `Transfer`, `CreateObjectWithPropertiesAndData`, `CreateObjectWithPropertiesOnly`, `Move`, `Copy`, `SetValues`);
  - any `fopen` or `open` call on a device object whose mode argument isn't the literal `"r"` (or `AfcFileOpenMode.RDONLY`);
  - any import of a pymobiledevice3 service other than `afc`, `lockdown` and `usbmux`.
- It must not flag local file writes in other modules. Include self-tests: small code strings that must pass and fail.
- **Accept:** it passes on the current tree and catches each bad sample.

## M1 — CLI core

### A2 — Sources base + FakeSource  (deps: A0)
- `sources/base.py`: frozen dataclass `SourceFile(path, size, mtime)`; a `PhotoSource` Protocol with `device_id()`, `device_name()`, `list_files() -> Iterator[SourceFile]`, `open(path) -> BinaryIO` and `close()`. Typed errors: `SourceError` → `DeviceLocked`, `DeviceUntrusted`, `DeviceDisconnected`, `NoDriver`, `ShortRead`, `ConnectionFailed` (the only error that triggers the WPD fallback, decision 4).
- `sources/fake.py`: `FakeSource` backed by in-memory bytes or a temp dir. It can be configured with a device id and name, and failure injection: disconnect or lock after N bytes or files, short read on a given path, a corrupt byte on a given read attempt, throttling to bytes/sec, and a zero-size placeholder. It can be reconfigured from another thread (the server's fake mode does this). Include a deterministic library generator (`make_library(n, seed)`) with Live Photo pairs, duplicate content, `.AAE` and `IMG_E` files.
- **Accept:** unit tests for every injection.

### A3 — Manifest  (deps: A0)
- `manifest.py`: the schema from the spec plus decisions 12–14 (a `devices` table, nullable fields on failed rows, run rows created at the start). `PRAGMA journal_mode=DELETE`, `synchronous=FULL`, and an integrity check at open → `ManifestCorrupt`. Methods: `open/create`, `get_device_folder(udid, name)`, `lookup_key`, `find_by_hash`, `upsert_file` (in one transaction with the caller's commit step), `start_run`, `finish_run`, `ok_keys_for_device` (a bulk set, for 50k speed), `last_run`.
- **Accept:** tests for schema, upsert-retry-updates-same-row, the unique key, integrity failure (a corrupted file raises and is never replaced), and the devices folder-name clash suffix.

### A4 — Dates  (deps: A0)
- `dates.py`: `capture_date(path_on_disk, ext, mtime) -> (datetime | None, source)`. Photos: `exifread` `DateTimeOriginal`, including HEIC. Videos: a small pure-Python reader for QuickTime/MP4 atoms (`moov/meta` key `com.apple.quicktime.creationdate`, then `moov/mvhd` creation time, with the 1904 epoch; treat 0 as missing). Then mtime, then None, which means `Unknown-date`. Add Live Photo pairing helpers (decision 8).
- Tests build small synthetic JPEG-EXIF and MOV atom fixtures in code; don't commit binary blobs over 50 KB.
- **Accept:** tests for each branch, including a corrupt header that falls back to mtime.

### A5 — Drive (basic)  (deps: A3)
- `drive.py`: `BackupRoot(path)` handles `PhoneBackup\`, marker create/read (drive id UUID, created, app version), the staging dir, the logs dir, stray-partial and staging cleanup, and safe folder and file names (Windows reserved names, trailing dots and spaces, invalid characters). Free space via `shutil.disk_usage`; filesystem type via `GetVolumeInformationW` (ctypes) behind a function that tests can mock.
- **Accept:** tests on `tmp_path`.

### A6 — Copier  (deps: A2, A3, A4, A5)
- `copier.py`: `copy_one` follows spec step 7 together with decisions 1–3. Stream from the source in 4 MB chunks and hash (BLAKE3) in the same pass into `staging/<uuid>.partial`; check the byte count against `source_size` (else `ShortRead`); flush and `os.fsync`; re-read with no OS buffering (Windows `FILE_FLAG_NO_BUFFERING` via ctypes, aligned reads; fall back with a log line); compare. Then, under the commit lock: find by hash → record a duplicate row; else pick the name (date folder, `_2`/`_3` suffix, adopting an existing same-hash file per decision 2), rename, upsert the manifest row, and commit. Retry up to 3 times on mismatch, then a `failed` row. It never overwrites.
- A worker pool (`ThreadPoolExecutor`, default 3) with an `events` callback (see A8) and a cancel flag.
- Fault-injection hook points `LSS_FAULT=<point>` (e.g. `after_partial_write`, `after_fsync`, `after_rename`, `before_commit`), read from env, so that A12 can kill the process at each one.
- **Accept:** feature 5 tests: a happy path; a corrupt write (FakeSource corrupts on attempt 1) is caught and retried; persistent corruption → failed after 3; a short read → failed and counted; a never-overwrite test.

### A7 — AfcSource  (deps: A2, A1)
- `sources/afc.py`: adapt `lockdown_session`, `afc_walk` (concurrency 16) and `afc_read` from `spike/m0_benchmark.py`. A synchronous facade over an asyncio loop on a background thread. Read-only. Map pymobiledevice3 exceptions to the A2 errors (locked/password-protected → `DeviceLocked`, pairing/trust → `DeviceUntrusted`, no device or usbmux failure → `ConnectionFailed`, mid-stream drop → `DeviceDisconnected`). Detect the Apple Mobile Device service (Windows service query, mockable) → `NoDriver`.
- Unit tests mock the pymobiledevice3 classes. Add one `@pytest.mark.hardware` smoke test.
- **Accept:** the mocked tests and A1 pass.

### A8 — Core API + events + report + CLI  (deps: A6, A7)
- `events.py`: dataclass events (`Progress`, `Paused`, `Resumed`, `FileFailed`, `SourceSwitched`, `Finished`, `StateChanged`) shaped to match the contract's SSE payloads.
- `core.py`: `run_backup(source_factory, drive_root, options, events) -> Report` running spec run-flow steps 1–8 (M1 version: skip-by-key only); `device_info(source_factory)`.
- `report.py`: a report object matching the contract's report, a printed summary (feature 8: copied, skipped, failed, bytes, duration), and the log file `logs/YYYY-MM-DD_HHMM.log`.
- `cli.py`: `backup --drive E: [--workers N]`, `status --drive E:` and `device` (prints name, item count and total size, with elapsed seconds; locked/untrusted messages name the fix). A hidden `--fake` flag uses a `FakeSource` library for tests and demos.
- **Accept:** CLI tests via `subprocess` with `--fake` and a `tmp_path` drive; the end-to-end FakeSource backup verifies every destination file's hash against the source; feature 1 is tested with FakeSource and mocked AFC errors.

### A9 — M1 report  (deps: A1–A8)
- `docs/reports/M1.md`: features 1, 5, 8 and 9 as PASS, FAIL or UNVERIFIED (hardware), with the test names; the gap defaults used; the hardware checks still owed.

## M2 — Robustness

### A10 — Planner + incremental + missing-file recheck  (deps: A8)
- `planner.py`: listing × manifest → a to-do list, byte estimate, skip count, skipped-extension counts (decisions 6 and 15), and a re-copy of `ok` rows whose file is missing or the wrong size (decision 7, via one `os.scandir` pass per folder).
- **Accept:** feature 4: a `@pytest.mark.slow` test with 50,000 FakeSource items, after a full first backup (the content can be tiny), reruns with 0 copied in under 60 s wall time; it must also run in the default suite at 5,000 items.

### A11 — Dedup, naming, Live Photos, two phones  (deps: A10)
- Feature 6 and decisions 2, 8 and 12. Tests: identical content across paths and across devices is stored once; a name clash with different content gives `_2`, then `_3`; Live Photo pairs share a folder and a suffix; two phones get separate folders and a shared hash index; renaming a phone keeps its folder.

### A12 — Resume / kill-at-any-step  (deps: A11)
- Feature 7. For each `LSS_FAULT` point, run the CLI with `--fake` in a subprocess and kill it there (`os._exit` at the hook), then rerun. Assert there are no `.partial` or staging leftovers, no duplicate files, no missing files, every file's hash matches its manifest, and the manifest passes its integrity check.

### A13 — Pre-flight  (deps: A10)
- Feature 3: bytes to copy, a block below `to_copy_bytes * 1.05` free, a FAT32 block when any file > 4 GiB − 1, a warning with the placeholder count, and the contract's blocker/warning codes.

### A14 — Drive listing by USB bus  (deps: A5)
- Feature 2 and decision 9: list volumes, map them to disks, keep `BusTypeUsb` (`IOCTL_STORAGE_QUERY_PROPERTY` via ctypes, or WMI `MSFT_Disk.BusType = 7` via a PowerShell subprocess as fallback), exclude the system drive, report filesystem, free space and total, and set `known` from the marker. Every WinAPI or subprocess call sits behind an interface; tests use fakes. One `hardware` test.

### A15 — WpdSource + fallback  (deps: A7, A2)
- `sources/wpd.py`, adapted from `spike/wpd_com.py`: read-only; per-thread COM init; maps to the A2 errors. `sources/select.py`: try AFC; on `ConnectionFailed` only, switch to WPD, emit `SourceSwitched` and log it. Never fall back on locked or untrusted. A1 must still pass, since WPD calls are in its mutation set. The tests mock COM. The M2 report flags WPD as UNVERIFIED on hardware.

### A16 — Edge cases  (deps: A12, A13, A15)
One test each, all with FakeSource:
- a disconnect or lock mid-run → `Paused` with "Reconnect and unlock" → the source comes back → `Resumed` → finishes, with no dup or missing file;
- the drive pulled mid-run (make the destination folder vanish or raise `OSError`) → outcome `stopped`, `drive_removed`; the next run cleans partials and completes;
- the drive full mid-run (`ENOSPC` injection) → `stopped`, `drive_full`, with the remaining count and bytes;
- two iPhones (covered in A11; reference it);
- a missing date → mtime → `Unknown-date`;
- AFC connect fails → WPD with the switch logged.
Pause/resume lives in `core.py`: it polls the source factory every 2 s and gives up after a configurable timeout (default: never).

### A17 — M2 report  (deps: A10–A16)
- `docs/reports/M2.md`: features 2, 3, 4, 6 and 7 plus each edge case → test names, PASS or UNVERIFIED.

## M3 — App (server: lane A; UI: lane B)

### S1 — Server core  (deps: A8; can start before M2 ends, against the M1 core)
- `local_storage_squared/server/`: a FastAPI app factory, `models.py` (Pydantic, mirroring the contract), the auth middleware (token cookie, Host, Origin), every `/api` route in the contract, SSE through a thread-safe broadcaster that the core's `events` callback feeds, a single-backup lock, and the backup run on a worker thread. Serve `web/dist` with an SPA fallback.
- `python -m local_storage_squared.server [--port] [--no-browser]`: makes a random token, starts uvicorn on 127.0.0.1, prints the URL, and opens the browser at `/?token=…`.
- **Accept:** `httpx`/`TestClient` tests for each route, each auth rejection (wrong host, wrong origin, no cookie, bad token), a `409` on a second backup, and an SSE event order for a FakeSource run.

### S2 — Fake mode  (deps: S1, A16)
- `LSS_FAKE=1`: the `/api/_fake/*` routes from the contract drive a shared `FakeSource` and a temp-dir drive reported as `F:\`. Disconnect, lock, drive pull and drive full go through the same code paths as A16.
- **Accept:** a test for each fake route, plus a full fake backup over HTTP.

### U1 — Web scaffold  (lane B; deps: A0)
- `web/`: Vite + React 18 + TypeScript (`strict: true`), eslint (typescript-eslint, react-hooks), Vitest + Testing Library, Playwright (Chromium only). `npm run dev|build|lint|typecheck|test|e2e`. Vite dev proxy `/api` → `http://127.0.0.1:8765`. Plain CSS modules, no UI library. Use an accessible, calm design: system font, clear status colours, large Back up button, AA contrast.
- **Accept:** `npm ci && npm run lint && npm run typecheck && npm run test && npm run build` succeed.

### U2 — API client + types + mock  (lane B; deps: U1)
- `src/api/types.ts` mirrors the contract exactly; `src/api/client.ts` uses typed fetch with the error shape → `ApiError`, plus an SSE subscription with auto-reconnect and an initial `GET /api/backup` resync. Write MSW handlers for unit tests that implement the contract (including the fake-mode states).
- **Accept:** client unit tests, including the error mapping and SSE reconnect.

### U3 — UI components + state  (lane B; deps: U2)
- `DeviceCard` (every device state with message and fix; name, item count, total size), `DrivePicker` (list, filesystem, free space, known badge, unusable reason, Refresh), `PreflightPanel` (bytes and counts, blockers that disable Back up, warnings), `BackupButton`, `ProgressView` (bar, files and bytes, speed, ETA, current file, Cancel), `PauseBanner` ("Reconnect and unlock the iPhone."), and `ReportView` (all report fields, failed-files list, log path, stop reason with remaining count and bytes).
- App state: a reducer driven by the SSE `status` and `device` events; the device is polled every 2 s while idle; reload recovers mid-run.
- **Accept:** Vitest tests for every component state, the reducer transitions, and a recovery-after-reload test with MSW.

### I1 — Integrate  (deps: S2, U3)
- Merge `overnight-web` into `overnight-build` (resolve conflicts only in `.gitignore` and docs; never rewrite lane A code to suit the UI; if the UI and the contract disagree, fix the UI). Remove the worktree after merging.
- Playwright config: `webServer` starts `uv run python -m local_storage_squared.server --port 8799 --no-browser --token e2e` with `LSS_FAKE=1`, after `npm run build`. Add a hidden `--token` flag for tests only.
- **Accept:** the app loads through the token URL, with no console errors.

### I2 — E2E + stability  (deps: I1)
- Playwright specs (each starts with `POST /api/_fake/reset`):
  1. a normal backup → the report shows the copied count = library size − duplicates, and 0 failed;
  2. a rerun → 0 copied, all skipped;
  3. a locked phone → the message and fix shown, Back up disabled;
  4. a mid-run disconnect → the pause banner → reconnect → finishes;
  5. cancel mid-run → the cancelled report;
  6. a drive pulled mid-run → the stopped report with `drive_removed`;
  7. low space → a blocker shown and Back up disabled;
  8. a reload mid-run → progress recovers.
- Use the speed throttle; use no fixed sleeps, only web-first assertions.
- **Stability gate:** `npx playwright test --repeat-each=3` passes with no retries, and no `console.error` occurs in any test (a fixture fails the test on one). Also `npm run lint`, `typecheck` and `test`, and `uv run pytest -q`, all pass.

### I3 — Launcher  (deps: I2)
- `launch.cmd` at the repo root: `cd` to the script's folder; if `web\dist` is missing, run `npm --prefix web ci && npm --prefix web run build`; then `uv run python -m local_storage_squared.server` (opens the browser). A `README.md` section covering one-time setup, daily use and troubleshooting (the uv/Apple Devices install notes from `spike/README.md`).
- **Accept:** a test that runs the server module with `--no-browser` and checks the printed URL answers `/api/health` with the token cookie. The double-click itself is UNVERIFIED (morning checklist).

### I4 — M3 report + overnight summary  (deps: I3)
- `docs/reports/M3.md`: the M3 exit check per decisions.md; UI stability evidence (command output tails).
- `docs/reports/OVERNIGHT.md`: a table of every task → DONE, BLOCKED or SKIPPED with its commit SHA; each milestone exit check → PASS, FAIL or UNVERIFIED; the gap defaults used; known issues; **the morning hardware checklist**:
  1. `winget install astral-sh.uv` if needed, then `uv sync`;
  2. `uv run local-storage-squared device` with the phone plugged in and unlocked (feature 1: ≤ 10 s);
  3. `uv run local-storage-squared backup --drive E:` to a real USB drive, then check the report and the log on the drive;
  4. rerun → 0 copied, under 60 s;
  5. `uv run pytest -m hardware`;
  6. pull the phone mid-run → pause → replug → it resumes;
  7. the WPD fallback check (how to force it);
  8. double-click `launch.cmd` → a full backup from the page.
