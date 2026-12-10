/**
 * App state reducer driven by SSE events (status, device, progress, paused,
 * resumed, finished) plus a few UI-local actions (drive selection, preflight).
 *
 * The reducer is the single source of truth for what the UI renders. The SSE
 * `status` event carries the full backup snapshot (GET /api/backup), so the
 * reducer can fully reconstruct backup state after a reload from one event —
 * this is what powers recovery-after-reload.
 */

import type {
  BackupProgress,
  BackupStatusResponse,
  DeviceResponse,
  PauseInfo,
  PreflightResponse,
  ReportObject,
  SseEvent,
} from '../api/types'

export interface AppState {
  /** Latest device snapshot, or null before the first device event/poll. */
  device: DeviceResponse | null
  /** Full latest backup snapshot from GET /api/backup or an SSE status event. */
  backup: BackupStatusResponse
  /** The drive root the user has selected (UI-local). */
  selectedDrive: string | null
  /** Latest preflight result for the selected drive (UI-local). */
  preflight: PreflightResponse | null
  /** True while a preflight request is in flight (UI-local). */
  preflightLoading: boolean
}

export const IDLE_BACKUP: Extract<BackupStatusResponse, { state: 'idle' }> = {
  state: 'idle',
  run_id: null,
  drive: null,
  progress: null,
  pause: null,
  report: null,
}

export function initialState(): AppState {
  return {
    device: null,
    backup: IDLE_BACKUP,
    selectedDrive: null,
    preflight: null,
    preflightLoading: false,
  }
}

export type AppAction =
  | { type: 'sse'; event: SseEvent }
  | { type: 'selectDrive'; drive: string | null }
  | { type: 'preflightStart' }
  | { type: 'preflightResult'; preflight: PreflightResponse }
  | { type: 'preflightClear' }

/**
 * Apply a progress delta on top of the current backup snapshot without losing
 * the run_id/drive/state carried by the last status event.
 */
function withProgress(
  backup: BackupStatusResponse,
  progress: BackupProgress,
): BackupStatusResponse {
  // progress events only make sense during an active/paused run; ignore
  // otherwise so a stray late event can't corrupt an idle/terminal snapshot.
  if (
    backup.state === 'preparing' ||
    backup.state === 'copying' ||
    backup.state === 'finishing' ||
    backup.state === 'paused'
  ) {
    return { ...backup, progress }
  }
  return backup
}

function withPause(
  backup: BackupStatusResponse,
  pause: PauseInfo,
): BackupStatusResponse {
  return {
    state: 'paused',
    run_id: backup.run_id ?? 0,
    drive: backup.drive ?? '',
    progress: backup.progress,
    pause,
    report: null,
  }
}

function withResumed(backup: BackupStatusResponse): BackupStatusResponse {
  // Resuming returns to copying; keep the known run_id/drive/progress.
  if (backup.state === 'paused') {
    return {
      state: 'copying',
      run_id: backup.run_id,
      drive: backup.drive,
      progress: backup.progress,
      pause: null,
      report: null,
    }
  }
  return backup
}

function withFinished(
  backup: BackupStatusResponse,
  report: ReportObject,
): BackupStatusResponse {
  const terminalState =
    report.outcome === 'completed'
      ? 'done'
      : report.outcome === 'cancelled'
        ? 'cancelled'
        : 'stopped'
  return {
    state: terminalState,
    run_id: report.run_id,
    drive: backup.drive ?? '',
    progress: backup.progress,
    pause: null,
    report,
  }
}

function reduceSse(state: AppState, event: SseEvent): AppState {
  switch (event.type) {
    case 'status':
      // Full snapshot wins outright — this is the resync/recovery path.
      return { ...state, backup: event.data }
    case 'device':
      return { ...state, device: event.data }
    case 'progress':
      return { ...state, backup: withProgress(state.backup, event.data) }
    case 'paused':
      return { ...state, backup: withPause(state.backup, event.data) }
    case 'resumed':
      return { ...state, backup: withResumed(state.backup) }
    case 'finished':
      return { ...state, backup: withFinished(state.backup, event.data) }
    case 'file_failed': {
      // Reflect the failed count immediately if we have live progress.
      const b = state.backup
      if (b.progress) {
        return {
          ...state,
          backup: {
            ...b,
            progress: { ...b.progress, failed_files: b.progress.failed_files + 1 },
          } as BackupStatusResponse,
        }
      }
      return state
    }
    case 'source_switched':
    case 'ping':
      // No state change; handled elsewhere (logging / banners) if needed.
      return state
    default:
      return state
  }
}

export function reducer(state: AppState, action: AppAction): AppState {
  switch (action.type) {
    case 'sse':
      return reduceSse(state, action.event)
    case 'selectDrive':
      return { ...state, selectedDrive: action.drive, preflight: null }
    case 'preflightStart':
      return { ...state, preflightLoading: true }
    case 'preflightResult':
      return { ...state, preflight: action.preflight, preflightLoading: false }
    case 'preflightClear':
      return { ...state, preflight: null, preflightLoading: false }
    default:
      return state
  }
}

// ---------------------------------------------------------------------------
// Derived selectors
// ---------------------------------------------------------------------------

/** True while a backup is actively running (not idle, not terminal). */
export function isRunning(state: AppState): boolean {
  const s = state.backup.state
  return (
    s === 'preparing' || s === 'copying' || s === 'paused' || s === 'finishing'
  )
}

/** True when the device is fully ready for a backup. */
export function isDeviceReady(state: AppState): boolean {
  return state.device?.state === 'ready'
}

/** True when the UI should poll GET /api/device (idle and not running). */
export function shouldPollDevice(state: AppState): boolean {
  return !isRunning(state)
}

/**
 * Whether the Back up action should be enabled: a ready device, a selected
 * usable drive, a preflight with no blockers, and nothing already running.
 */
export function canStartBackup(state: AppState): boolean {
  if (isRunning(state)) return false
  if (!isDeviceReady(state)) return false
  if (!state.selectedDrive) return false
  if (state.preflightLoading) return false
  if (!state.preflight) return false
  return state.preflight.blockers.length === 0
}
