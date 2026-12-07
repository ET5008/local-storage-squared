# Overnight run state

(The lead updates this file after every step. `RUN COMPLETE` goes on the first line when finished.)

## Environment problems
- **Lane B worktree `../lss-web` is uncommittable in this sandbox.** `cd`/`cp` into it are hard-blocked (even with sandbox override), `git -C` is not in the permission allowlist, and subagents hit the same `cd`-before-git guard. The worktree can therefore never receive commits. **Mitigation (see Overnight decisions):** lane B (U1–U3) runs in the MAIN tree under `web/` on `overnight-build`; the `../lss-web` worktree is removed; I1 becomes a no-op (lanes already unified). Lane B is still built/verified via `npm --prefix web ...` from the main dir, which works.

## Tasks
Status is one of: TODO, IN PROGRESS (time), DONE (sha), BLOCKED (reason), SKIPPED (reason).

| ID | Lane | Status | Notes |
| --- | --- | --- | --- |
| A0 | A | DONE d2b4598 | skeleton; conftest maps pytest exit 5→0 for empty suite (drop in final review) |
| A1 | A | DONE 3061f53 | phone-safety test (reviewed; absent-mode flag fix applied) |
| A2 | A | DONE 5c3bf23 | sources base + FakeSource; reviewed, 4 findings fixed; 85 passed |
| A3 | A | IN PROGRESS (12:12) | manifest (sqlite) |
| A4 | A | TODO | |
| A5 | A | TODO | |
| A6 | A | TODO | |
| A7 | A | TODO | |
| A8 | A | TODO | |
| A9 | A | TODO | |
| A10 | A | TODO | |
| A11 | A | TODO | |
| A12 | A | TODO | |
| A13 | A | TODO | |
| A14 | A | TODO | |
| A15 | A | TODO | |
| A16 | A | TODO | |
| A17 | A | TODO | |
| S1 | A | TODO | |
| S2 | A | TODO | |
| U1 | B | DONE 6f85939 | web scaffold; built in main tree web/ (worktree removed); verified npm build/lint/typecheck/test |
| U2 | B | IN PROGRESS (12:12) | api client+types+msw (main tree web/) |
| U3 | B | TODO | |
| I1 | I | TODO | |
| I2 | I | TODO | |
| I3 | I | TODO | |
| I4 | I | TODO | |

## Contract changes
- none yet

## Overnight decisions
- 2026-12-07: Lane B is built in the main tree under `web/` on `overnight-build`, not in the `../lss-web`/`overnight-web` worktree, because the sandbox makes the worktree uncommittable (see Environment problems). Consequence: I1 (merge overnight-web→overnight-build) is a no-op; recorded as such. All lane B acceptance still runs via `npm --prefix web`.

## Log
- (time) entries, newest last
- 10:32 lead start #1. Fresh tree, all tasks TODO. Deadline 13:00. Starting A0 (skeleton).
