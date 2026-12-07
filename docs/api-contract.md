# API contract: local server ↔ React UI

Lane A (Python, `local_storage_squared/server/`) and lane B (React, `web/`) both build against this file. **Neither lane changes it alone.** If a change is truly needed, the orchestrator edits this file, commits it, and tells both lanes. TypeScript types live in `web/src/api/types.ts` and must mirror this file exactly; Python models live in `local_storage_squared/server/models.py` (Pydantic).

All JSON uses `snake_case`. Sizes are integer bytes. Times are ISO 8601 UTC strings. Paths sent to the UI are display strings.

## Auth and transport
- The server binds `127.0.0.1:<port>` (default 8765; `--port 0` picks a free port and prints it).
- `GET /?token=<t>` with the correct token sets the cookie `lss_session=<t>` (HttpOnly, SameSite=Strict, Path=/) and redirects `302` to `/`. A wrong or missing token on `/` without a valid cookie returns `403` with a short HTML page: "Open the app with launch.cmd".
- Every `/api/*` route requires a valid cookie → else `401 {"error": {"code": "unauthorized", ...}}`.
- `Host` must be `127.0.0.1:<port>` or `localhost:<port>` → else `400`. `POST` requests must carry an `Origin` equal to `http://127.0.0.1:<port>` or `http://localhost:<port>` → else `403`.
- Static files from `web/dist` are served at `/` (SPA fallback to `index.html`) once the cookie is valid.
- In dev, Vite proxies `/api` to the server, and the server accepts `LSS_DEV_ORIGIN` (e.g. `http://localhost:5173`) as an extra allowed Origin and Host.

### Error shape
Any non-2xx JSON response:
```json
{ "error": { "code": "drive_not_found", "message": "Drive E: is not connected.", "fix": "Plug the drive back in and press Retry." } }
```
`fix` is optional. Codes: `unauthorized`, `bad_host`, `bad_origin`, `not_found`, `validation`, `backup_running`, `no_device`, `device_locked`, `device_untrusted`, `no_driver`, `drive_not_found`, `system_drive`, `preflight_blocked`, `manifest_corrupt`, `internal`.

## Endpoints

### `GET /api/health`
`200 {"version": "0.1.0", "fake": false}` (`fake` is true in `LSS_FAKE=1` mode).

### `GET /api/device`
Polled by the UI every 2 s while no backup is running. It must answer within 10 s of plug-in (feature 1); listing is cached per device and refreshed when the device changes.
```json
{
  "state": "ready",
  "message": "iPhone is ready.",
  "fix": null,
  "device": {
    "id": "00008110-…",
    "name": "Alex's iPhone",
    "source": "afc",
    "item_count": 10268,
    "total_bytes": 34228935497
  }
}
```
`state` is one of:

| state | `device` | message / fix example |
| --- | --- | --- |
| `none` | null | "No iPhone connected." / "Plug in the iPhone with a data cable." |
| `no_driver` | null | "Apple's device drivers are missing." / "Install Apple Devices from the Microsoft Store, then reconnect." |
| `locked` | partial (`id`, `name` may be null) | "iPhone is locked." / "Unlock the iPhone." |
| `untrusted` | partial | "This PC isn't trusted yet." / "Unlock the iPhone and tap Trust." |
| `listing` | partial, counts null | "Reading the photo library…" |
| `ready` | full | "iPhone is ready." |
| `error` | null | the error's message and fix |

### `GET /api/drives`
```json
{
  "drives": [
    {
      "root": "E:\\",
      "label": "BACKUP",
      "filesystem": "exFAT",
      "free_bytes": 400000000000,
      "total_bytes": 500000000000,
      "known": true,
      "last_backup_at": "2026-12-01T20:15:00Z",
      "usable": true,
      "reason": null
    }
  ]
}
```
USB drives only (decision 9). `known` means `PhoneBackup\.local-storage-squared\marker.json` exists. `usable` is false with a `reason` for an unsupported filesystem or no write access. The system drive never appears.

### `POST /api/preflight`
Request `{"drive": "E:\\"}`. Requires a `ready` device.
```json
{
  "drive": "E:\\",
  "device_id": "00008110-…",
  "to_copy_count": 412,
  "to_copy_bytes": 1830000000,
  "skip_count": 9856,
  "recopy_count": 0,
  "free_bytes": 400000000000,
  "required_bytes": 1921500000,
  "blockers": [ { "code": "low_space", "message": "Needs 1.9 GB, the drive has 1.2 GB free." } ],
  "warnings": [ { "code": "placeholders", "message": "3 files are empty on the phone and may only be in iCloud.", "count": 3 } ],
  "skipped_extensions": { ".aae": 20 }
}
```
Blocker codes: `low_space`, `fat32_large_file`, `drive_unusable`, `manifest_corrupt`. Warning codes: `placeholders`, `optimize_storage`, `wpd_fallback`. A preflight with blockers still returns `200`.

### `POST /api/backup`
Request `{"drive": "E:\\", "workers": 3}` (`workers` is optional, 1–8). The server re-runs pre-flight; if there are blockers → `422 preflight_blocked`. If a backup is running → `409 backup_running`. On success → `202 {"run_id": 17}`.

### `POST /api/backup/cancel`
`202 {}`. Workers finish or discard their current file. There's no partial commit; the run ends with outcome `cancelled`. `409` if nothing is running.

### `GET /api/backup`
The current status snapshot, so the UI recovers after a reload:
```json
{
  "state": "copying",
  "run_id": 17,
  "drive": "E:\\",
  "progress": {
    "total_files": 412, "done_files": 120, "failed_files": 1,
    "total_bytes": 1830000000, "done_bytes": 540000000,
    "bytes_per_sec": 36000000, "eta_seconds": 36,
    "current_files": ["/DCIM/115APPLE/IMG_5899.MOV"]
  },
  "pause": null,
  "report": null
}
```
`state` is one of `idle`, `preparing`, `copying`, `paused`, `finishing`, `done`, `cancelled`, `stopped`, `failed`.
- `paused`: `pause` = `{"reason": "phone_disconnected" | "phone_locked", "message": "Reconnect and unlock the iPhone."}`. The run resumes on its own when the phone is back.
- `done`, `cancelled`, `stopped` (the drive was pulled or filled): `report` is set (see below).
- `failed`: `report` may be null, and `error` = an error object.
`progress` is null in `idle`.

### `GET /api/events` (server-sent events)
The stream stays open. Each message has `event:` and `data:` (JSON). On connect, the server first sends a `status` event with the snapshot above.

| event | data |
| --- | --- |
| `status` | the full `GET /api/backup` snapshot (sent on connect and on every state change) |
| `progress` | the `progress` object (at most 4 per second) |
| `paused` | `{"reason": "...", "message": "..."}` |
| `resumed` | `{}` |
| `file_failed` | `{"path": "...", "reason": "hash mismatch after 3 retries"}` |
| `source_switched` | `{"from": "afc", "to": "wpd", "reason": "..."}` |
| `finished` | the report |
| `device` | the `GET /api/device` body, whenever the device state changes |
| `ping` | `{}` every 15 s |

### `GET /api/runs/last?drive=E:\`
`200` with the last report for that drive, or `404 not_found`.

### Report object
```json
{
  "run_id": 17,
  "outcome": "completed",
  "started_at": "...", "ended_at": "...", "duration_seconds": 61.4,
  "copied": 411, "skipped": 9856, "duplicates": 3, "failed": 1, "bytes": 1829000000,
  "failed_files": [ { "path": "/DCIM/…", "reason": "…" } ],
  "stop_reason": null,
  "remaining_count": 0, "remaining_bytes": 0,
  "warnings": [ { "code": "placeholders", "message": "…", "count": 3 } ],
  "log_path": "E:\\PhoneBackup\\.local-storage-squared\\logs\\2026-12-07_0315.log",
  "source": "afc"
}
```
`outcome` is one of `completed`, `cancelled`, `stopped`. `stop_reason` is `drive_removed`, `drive_full` or null.

## Fake mode (`LSS_FAKE=1`) — test-only routes
They exist only when `LSS_FAKE=1`; otherwise `404`. They need the same cookie and Origin checks. The fake phone is a `FakeSource` with a deterministic library (default 60 files, mixed extensions, including Live Photo pairs and one duplicate pair). The fake drive is a temporary folder reported as `F:\` (label `FAKEUSB`, exFAT).

| route | body | effect |
| --- | --- | --- |
| `POST /api/_fake/device` | `{"state": "none" \| "locked" \| "untrusted" \| "no_driver" \| "ready"}` | sets the phone state; `none` mid-run means a disconnect, `locked` a lock |
| `POST /api/_fake/drive` | `{"present": bool, "free_bytes": int \| null, "filesystem": "exFAT" \| "NTFS" \| "FAT32" \| null}` | pull or insert the drive, simulate a full or FAT32 drive |
| `POST /api/_fake/library` | `{"files": int, "add": int, "big_file": bool, "placeholders": int}` | reset or grow the library |
| `POST /api/_fake/speed` | `{"bytes_per_sec": int \| null}` | throttle reads so the e2e tests can act mid-run |
| `POST /api/_fake/reset` | `{}` | back to defaults, a fresh empty drive, no run |
