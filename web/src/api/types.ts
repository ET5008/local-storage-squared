/**
 * TypeScript types mirroring docs/api-contract.md exactly.
 * snake_case fields throughout. No `any`.
 */

// ---------------------------------------------------------------------------
// Error shape
// ---------------------------------------------------------------------------

export type ErrorCode =
  | 'unauthorized'
  | 'bad_host'
  | 'bad_origin'
  | 'not_found'
  | 'validation'
  | 'backup_running'
  | 'no_device'
  | 'device_locked'
  | 'device_untrusted'
  | 'no_driver'
  | 'drive_not_found'
  | 'system_drive'
  | 'preflight_blocked'
  | 'manifest_corrupt'
  | 'internal'

export interface ApiErrorBody {
  code: ErrorCode
  message: string
  fix?: string
}

export interface ApiErrorResponse {
  error: ApiErrorBody
}

// ---------------------------------------------------------------------------
// GET /api/health
// ---------------------------------------------------------------------------

export interface HealthResponse {
  version: string
  fake: boolean
}

// ---------------------------------------------------------------------------
// GET /api/device
// ---------------------------------------------------------------------------

export type DeviceState =
  | 'none'
  | 'no_driver'
  | 'locked'
  | 'untrusted'
  | 'listing'
  | 'ready'
  | 'error'

export interface DeviceInfo {
  /** null for partial device in `locked`/`untrusted` states */
  id: string | null
  /** null for partial device in `locked`/`untrusted` states */
  name: string | null
  source: string
  /** null while in `listing` state */
  item_count: number | null
  /** null while in `listing` state */
  total_bytes: number | null
}

export interface DeviceResponse {
  state: DeviceState
  message: string
  fix: string | null
  /** null for none/no_driver/error states; partial for locked/untrusted/listing */
  device: DeviceInfo | null
}

// ---------------------------------------------------------------------------
// GET /api/drives
// ---------------------------------------------------------------------------

export interface DriveInfo {
  root: string
  label: string
  filesystem: string
  free_bytes: number
  total_bytes: number
  known: boolean
  last_backup_at: string | null
  usable: boolean
  reason: string | null
}

export interface DrivesResponse {
  drives: DriveInfo[]
}

// ---------------------------------------------------------------------------
// POST /api/preflight
// ---------------------------------------------------------------------------

export interface PreflightRequest {
  drive: string
}

export interface PreflightBlocker {
  code: 'low_space' | 'fat32_large_file' | 'drive_unusable' | 'manifest_corrupt'
  message: string
}

export interface PreflightWarning {
  code: 'placeholders' | 'optimize_storage' | 'wpd_fallback'
  message: string
  count: number
}

export interface PreflightResponse {
  drive: string
  device_id: string
  to_copy_count: number
  to_copy_bytes: number
  skip_count: number
  recopy_count: number
  free_bytes: number
  required_bytes: number
  blockers: PreflightBlocker[]
  warnings: PreflightWarning[]
  skipped_extensions: Record<string, number>
}

// ---------------------------------------------------------------------------
// POST /api/backup
// ---------------------------------------------------------------------------

export interface BackupRequest {
  drive: string
  /** optional, 1–8 */
  workers?: number
}

export interface BackupStartResponse {
  run_id: number
}

// ---------------------------------------------------------------------------
// POST /api/backup/cancel
// ---------------------------------------------------------------------------

export type BackupCancelResponse = Record<string, never>

// ---------------------------------------------------------------------------
// GET /api/backup  (status snapshot)
// ---------------------------------------------------------------------------

export type BackupState =
  | 'idle'
  | 'preparing'
  | 'copying'
  | 'paused'
  | 'finishing'
  | 'done'
  | 'cancelled'
  | 'stopped'
  | 'failed'

export interface BackupProgress {
  total_files: number
  done_files: number
  failed_files: number
  total_bytes: number
  done_bytes: number
  bytes_per_sec: number
  eta_seconds: number
  current_files: string[]
}

export interface PauseInfo {
  reason: 'phone_disconnected' | 'phone_locked'
  message: string
}

/** Report object (also used in `finished` SSE event) */
export interface ReportObject {
  run_id: number
  outcome: 'completed' | 'cancelled' | 'stopped'
  started_at: string
  ended_at: string
  duration_seconds: number
  copied: number
  skipped: number
  duplicates: number
  failed: number
  bytes: number
  failed_files: Array<{ path: string; reason: string }>
  stop_reason: 'drive_removed' | 'drive_full' | null
  remaining_count: number
  remaining_bytes: number
  warnings: PreflightWarning[]
  log_path: string
  source: string
}

/** GET /api/backup response — state=idle */
export interface BackupStatusIdle {
  state: 'idle'
  run_id: null
  drive: null
  progress: null
  pause: null
  report: null
}

/** GET /api/backup response — state=preparing|copying|finishing */
export interface BackupStatusActive {
  state: 'preparing' | 'copying' | 'finishing'
  run_id: number
  drive: string
  progress: BackupProgress | null
  pause: null
  report: null
}

/** GET /api/backup response — state=paused */
export interface BackupStatusPaused {
  state: 'paused'
  run_id: number
  drive: string
  progress: BackupProgress | null
  pause: PauseInfo
  report: null
}

/** GET /api/backup response — terminal states with report */
export interface BackupStatusTerminal {
  state: 'done' | 'cancelled' | 'stopped'
  run_id: number
  drive: string
  progress: BackupProgress | null
  pause: null
  report: ReportObject
}

/** GET /api/backup response — state=failed */
export interface BackupStatusFailed {
  state: 'failed'
  run_id: number
  drive: string
  progress: BackupProgress | null
  pause: null
  report: ReportObject | null
  error?: ApiErrorBody
}

export type BackupStatusResponse =
  | BackupStatusIdle
  | BackupStatusActive
  | BackupStatusPaused
  | BackupStatusTerminal
  | BackupStatusFailed

// ---------------------------------------------------------------------------
// GET /api/runs/last
// ---------------------------------------------------------------------------

export type LastRunResponse = ReportObject

// ---------------------------------------------------------------------------
// SSE event payloads  (GET /api/events)
// ---------------------------------------------------------------------------

export type SseEventType =
  | 'status'
  | 'progress'
  | 'paused'
  | 'resumed'
  | 'file_failed'
  | 'source_switched'
  | 'finished'
  | 'device'
  | 'ping'

export interface SseStatusEvent {
  type: 'status'
  data: BackupStatusResponse
}

export interface SseProgressEvent {
  type: 'progress'
  data: BackupProgress
}

export interface SsePausedEvent {
  type: 'paused'
  data: PauseInfo
}

export interface SseResumedEvent {
  type: 'resumed'
  data: Record<string, never>
}

export interface SseFileFailedEvent {
  type: 'file_failed'
  data: { path: string; reason: string }
}

export interface SseSourceSwitchedEvent {
  type: 'source_switched'
  data: { from: string; to: string; reason: string }
}

export interface SseFinishedEvent {
  type: 'finished'
  data: ReportObject
}

export interface SseDeviceEvent {
  type: 'device'
  data: DeviceResponse
}

export interface SsePingEvent {
  type: 'ping'
  data: Record<string, never>
}

export type SseEvent =
  | SseStatusEvent
  | SseProgressEvent
  | SsePausedEvent
  | SseResumedEvent
  | SseFileFailedEvent
  | SseSourceSwitchedEvent
  | SseFinishedEvent
  | SseDeviceEvent
  | SsePingEvent

// ---------------------------------------------------------------------------
// Fake-mode route bodies  (LSS_FAKE=1 only)
// ---------------------------------------------------------------------------

export type FakeDeviceState = 'none' | 'locked' | 'untrusted' | 'no_driver' | 'ready'

export interface FakeDeviceRequest {
  state: FakeDeviceState
}

export interface FakeDriveRequest {
  present: boolean
  free_bytes: number | null
  filesystem: 'exFAT' | 'NTFS' | 'FAT32' | null
}

export interface FakeLibraryRequest {
  files: number
  add: number
  big_file: boolean
  placeholders: number
}

export interface FakeSpeedRequest {
  bytes_per_sec: number | null
}

export type FakeResetRequest = Record<string, never>
