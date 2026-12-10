# Overnight run summary — local-storage-squared

**Run ended at the hard deadline (17:15 local), 2026-12-08.** This is the
closing record written by the final lead (start #2). The run completed
**Milestone 1 (M1)** and all of **Lane B (the web UI, U1–U3)**. Milestone 2
(A11–A17), the signing/packaging tasks (S1–S2) and integration (I1–I4) were
**not reached** before the deadline, so no new tasks were started in this final
session — per the orchestrator, work was recorded and the run was closed rather
than carried past the deadline.

This run was **fakes-only** (decision 2026-12-06): no agent touched a phone or a
real drive or the network. Everything that needs real hardware is marked
UNVERIFIED and listed in the morning hardware checklist at the bottom.

## Final checks (run at close, this session)

- **Lane A (core/CLI), `uv run pytest -q`:** `216 passed, 3 deselected in
  24.9s` — run as `-k "not test_rerun_plans_zero_copies_fast"` to exclude the
  one blocked A10 test (see below). The 3 deselected are the `slow`/`hardware`
  marked tests. **The default full suite does NOT pass unaided** because
  `tests/test_planner.py::test_rerun_plans_zero_copies_fast[5000]` times out
  (120 s) — this is the A10 blocker, not a regression in committed work.
- **Phone-safety (hard rule, A1):** passes (part of the 216).
- **Lane B (web UI), `npm --prefix web run test`:** `11 files, 100 passed in
  25.8s`.

## Task ledger

| ID | Lane | Status | SHA / note |
| --- | --- | --- | --- |
| A0 | A | DONE | d2b4598 — skeleton (conftest still maps pytest exit 5→0 for empty suite; was slated to drop in final review — not done) |
| A1 | A | DONE | 3061f53 — phone-safety test |
| A2 | A | DONE | 5c3bf23 — sources base + FakeSource |
| A3 | A | DONE | faeb078 — manifest (sqlite) |
| A4 | A | DONE | 6cedd4c — dates (exif/mp4 atoms) |
| A5 | A | DONE | b3fd1c4 — drive BackupRoot (has a known ctypes bug, below) |
| A6 | A | DONE | b5c1004 — copier (stream+BLAKE3+verify, dedup/adopt, worker pool) |
| A7 | A | DONE | d4f113e — AfcSource (read-only sync facade) |
| A8 | A | DONE | 1ee61bc — core.run_backup + device_info + events + report + CLI |
| A9 | A | DONE | 30a1133 — **M1 report** (`docs/reports/M1.md`); M1 COMPLETE |
| A10 | A | **BLOCKED** | code committed 5816c91 ("progress", unreviewed); acceptance test times out in its setup helper — see Known issues. Cannot be DONE until it passes. |
| A11 | A | **NOT STARTED** | deadline; depends on A10 |
| A12 | A | **NOT STARTED** | deadline |
| A13 | A | **NOT STARTED** | deadline |
| A14 | A | **NOT STARTED** | deadline (was to fix the A5 drive ctypes bug) |
| A15 | A | **NOT STARTED** | deadline |
| A16 | A | **NOT STARTED** | deadline (pause/resume on disconnect) |
| A17 | A | **NOT STARTED** | deadline — **M2 report never written** |
| S1 | A | **NOT STARTED** | deadline (signing) |
| S2 | A | **NOT STARTED** | deadline (packaging) |
| U1 | B | DONE | 6f85939 — web scaffold (built in main tree `web/`) |
| U2 | B | DONE | 19a04e7 — api client + types + msw |
| U3 | B | DONE | 39b6c31 — UI components + reducer/controller (Lane B complete pre-integration) |
| I1 | I | **NOT STARTED** | deadline — would have been a no-op (lanes already unified in main tree; see decision 2026-12-07) |
| I2 | I | **NOT STARTED** | deadline (wire UI ↔ server) |
| I3 | I | **NOT STARTED** | deadline |
| I4 | I | **PARTIAL** | this file (`OVERNIGHT.md`) written; `docs/reports/M3.md` **not** written — integration (I1–I3) never ran, so there is no end-to-end M3 evidence to report honestly. |

## Milestone exit checks

- **M1 — PASS (with hardware owed).** Per `docs/reports/M1.md`: features 5, 8, 9
  PASS; feature 1 PASS (logic) / UNVERIFIED (the ≤10 s device-detect timing and
  real-AFC read need a phone). 208 passed at A9.
- **M2 — NOT REACHED.** A11–A17 never started; no M2 report exists.
- **M3 (UI) — NOT REACHED end-to-end.** Lane B is built and green in isolation
  (U1–U3, 100 web tests via MSW mocks), but it was never integrated with the
  real backend (I1–I3 not done), so the M3 exit check (double-click launch → a
  full backup from the page) is UNVERIFIED.

## Gap defaults relied on (decisions.md)

M1 implemented the M1 slice of decision 11 and relied on:
- **Decision 2026-12-06** — fakes-only overnight run (no phone, no real drive,
  no network).
- **Decision 1** — verify by re-reading with OS caching off
  (`FILE_FLAG_NO_BUFFERING`), plus an independent source re-read; buffered
  fallback still re-reads and verifies.
- **Decision 2** — adopt an existing same-hash file instead of writing a `_2`
  duplicate.
- **Decision 3** — unique partial names under the staging dir.
- **Decision 10** — the `device` command starts the 10 s detect timer.
- **Decisions 12–14** — manifest `devices` table (UDID → cleaned folder).
- **Decision 16** — the "install Apple Devices" prompt via AMDS/`sc query` seam.
- **Decision 2026-12-07** — Lane B built in the main tree under `web/` (the
  `../lss-web` worktree is uncommittable in this sandbox); I1 therefore a no-op.

Decisions for the unstarted M2/M3 work (planner rerun timing, WPD fallback,
pause/resume, signing/packaging) were **not** exercised this run.

## Known issues (for the morning)

1. **A10 planner rerun test times out — the one thing blocking a clean full
   suite.** `tests/test_planner.py::test_rerun_plans_zero_copies_fast[5000]`
   dies in its **setup** helper `_simulate_first_backup`, not in the measured
   rerun. The helper does O(n) per-file work for ~11k fake files — `open()` +
   `truncate()` + a sqlite `upsert_file` each — which exceeds the 120 s per-test
   timeout on this machine. The planner code itself (committed in 5816c91)
   appears complete but is **unreviewed**. Fix hint: the fake paths don't exist
   on disk, so `capture_date` always falls back to mtime — compute the date
   folder from mtime directly and batch/bypass the per-file disk+sqlite work so
   setup is cheap; then the measured rerun (<60 s) can actually be observed.
   Until it passes, A10 stays BLOCKED and must not be marked DONE.
2. **A5 drive bug (was slated for A14, not fixed).** `drive.py`
   `volume_filesystem`'s `GetVolumeInformationW` lacks ctypes `argtypes`/
   `restype`, so pointers truncate on 64-bit and it returns `""` on real
   hardware. Tests pass because the seam is mocked. Must be fixed before any
   real-drive run.
3. **A3 manifest `create()`** is idempotent (`CREATE IF NOT EXISTS`) but its
   docstring says it truncates — harmless, cosmetic.
4. **A0 conftest** still maps pytest exit code 5→0 for an empty suite; this was
   meant to be dropped in a final review that never happened.

## Morning hardware checklist (feature verification on real hardware)

1. `winget install astral-sh.uv` if needed, then `uv sync`.
2. `uv run local-storage-squared device` with the phone plugged in and unlocked
   (feature 1: must detect in ≤ 10 s).
3. `uv run local-storage-squared backup --drive E:` to a real USB drive, then
   check the report and the log written on the drive (confirm the
   no-buffering verify path runs, not just the fallback).
4. Rerun the same backup → **0 copied, under 60 s**. (Note: the automated
   version of this check is the currently-BLOCKED A10 test.)
5. `uv run pytest -m hardware`.
6. Pull the phone mid-run → it pauses → replug → it resumes. **Not implemented**
   — pause/resume on disconnect was A16, which was never started. Expect the run
   to leave a `.partial` that the next run reclaims (A6 handoff note), not a
   graceful pause.
7. The WPD fallback check (how to force it) — **not implemented** (M2 work).
8. Double-click `launch.cmd` → a full backup from the page — **not wired**: the
   UI (Lane B) is built but was never integrated with the backend (I1–I3), so
   this will not work end-to-end yet.

---

*Honest status: a solid, fully-tested M1 core + CLI and a fully-tested (but
un-integrated) web UI. The run stopped at the hard deadline with M2, packaging
and integration not started, and one unreviewed, test-blocked planner task
(A10). Nothing was pushed; all work is on `overnight-build`.*
