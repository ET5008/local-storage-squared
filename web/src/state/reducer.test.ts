import { describe, it, expect } from 'vitest'
import {
  reducer,
  initialState,
  canStartBackup,
  isRunning,
  isDeviceReady,
  shouldPollDevice,
  type AppState,
} from './reducer'
import type {
  BackupProgress,
  BackupStatusResponse,
  DeviceResponse,
  PreflightResponse,
  ReportObject,
} from '../api/types'

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const readyDevice: DeviceResponse = {
  state: 'ready',
  message: 'iPhone is ready.',
  fix: null,
  device: {
    id: '00008110-fake',
    name: "Alex's iPhone",
    source: 'afc',
    item_count: 60,
    total_bytes: 500_000_000,
  },
}

const lockedDevice: DeviceResponse = {
  state: 'locked',
  message: 'iPhone is locked.',
  fix: 'Unlock the iPhone.',
  device: { id: null, name: null, source: 'afc', item_count: null, total_bytes: null },
}

const progress: BackupProgress = {
  total_files: 60,
  done_files: 10,
  failed_files: 0,
  total_bytes: 500_000_000,
  done_bytes: 100_000_000,
  bytes_per_sec: 10_000_000,
  eta_seconds: 40,
  current_files: ['/DCIM/115APPLE/IMG_5899.MOV'],
}

const copyingStatus: BackupStatusResponse = {
  state: 'copying',
  run_id: 17,
  drive: 'F:\\',
  progress,
  pause: null,
  report: null,
}

const report: ReportObject = {
  run_id: 17,
  outcome: 'completed',
  started_at: '2026-12-07T03:14:00Z',
  ended_at: '2026-12-07T03:15:01Z',
  duration_seconds: 61.4,
  copied: 57,
  skipped: 0,
  duplicates: 2,
  failed: 1,
  bytes: 480_000_000,
  failed_files: [{ path: '/DCIM/IMG_0001.HEIC', reason: 'hash mismatch after 3 retries' }],
  stop_reason: null,
  remaining_count: 0,
  remaining_bytes: 0,
  warnings: [],
  log_path: 'F:\\PhoneBackup\\.local-storage-squared\\logs\\2026-12-07_0315.log',
  source: 'afc',
}

const okPreflight: PreflightResponse = {
  drive: 'F:\\',
  device_id: '00008110-fake',
  to_copy_count: 60,
  to_copy_bytes: 500_000_000,
  skip_count: 0,
  recopy_count: 0,
  free_bytes: 400_000_000_000,
  required_bytes: 525_000_000,
  blockers: [],
  warnings: [],
  skipped_extensions: { '.aae': 5 },
}

const blockedPreflight: PreflightResponse = {
  ...okPreflight,
  free_bytes: 1_000_000,
  blockers: [{ code: 'low_space', message: 'Needs 500 MB, the drive has 1 MB free.' }],
}

function withState(overrides: Partial<AppState>): AppState {
  return { ...initialState(), ...overrides }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe('reducer — initial state', () => {
  it('starts idle with no device and no drive', () => {
    const s = initialState()
    expect(s.device).toBeNull()
    expect(s.backup.state).toBe('idle')
    expect(s.selectedDrive).toBeNull()
    expect(s.preflight).toBeNull()
  })
})

describe('reducer — device events', () => {
  it('stores the device snapshot from a device event', () => {
    const s = reducer(initialState(), { type: 'sse', event: { type: 'device', data: readyDevice } })
    expect(s.device).toEqual(readyDevice)
    expect(isDeviceReady(s)).toBe(true)
  })

  it('updates when the device transitions ready -> locked', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'device', data: readyDevice } })
    s = reducer(s, { type: 'sse', event: { type: 'device', data: lockedDevice } })
    expect(s.device?.state).toBe('locked')
    expect(isDeviceReady(s)).toBe(false)
  })
})

describe('reducer — status events (snapshot wins)', () => {
  it('replaces backup state with a full status snapshot', () => {
    const s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    expect(s.backup).toEqual(copyingStatus)
    expect(isRunning(s)).toBe(true)
    expect(shouldPollDevice(s)).toBe(false)
  })

  it('returns to idle on an idle status snapshot', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    s = reducer(s, {
      type: 'sse',
      event: {
        type: 'status',
        data: { state: 'idle', run_id: null, drive: null, progress: null, pause: null, report: null },
      },
    })
    expect(s.backup.state).toBe('idle')
    expect(isRunning(s)).toBe(false)
    expect(shouldPollDevice(s)).toBe(true)
  })
})

describe('reducer — progress events', () => {
  it('merges a progress delta into the active backup', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    const newProgress: BackupProgress = { ...progress, done_files: 30, done_bytes: 250_000_000 }
    s = reducer(s, { type: 'sse', event: { type: 'progress', data: newProgress } })
    expect(s.backup.progress?.done_files).toBe(30)
  })

  it('ignores a progress event when idle', () => {
    const s = reducer(initialState(), { type: 'sse', event: { type: 'progress', data: progress } })
    expect(s.backup.state).toBe('idle')
    expect(s.backup.progress).toBeNull()
  })
})

describe('reducer — pause / resume', () => {
  it('moves to paused on a paused event with the pause info', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    s = reducer(s, {
      type: 'sse',
      event: {
        type: 'paused',
        data: { reason: 'phone_disconnected', message: 'Reconnect and unlock the iPhone.' },
      },
    })
    expect(s.backup.state).toBe('paused')
    expect(s.backup.pause?.message).toBe('Reconnect and unlock the iPhone.')
    // progress is preserved across the pause
    expect(s.backup.progress?.done_files).toBe(10)
  })

  it('moves back to copying on a resumed event', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    s = reducer(s, {
      type: 'sse',
      event: { type: 'paused', data: { reason: 'phone_locked', message: 'Reconnect and unlock the iPhone.' } },
    })
    s = reducer(s, { type: 'sse', event: { type: 'resumed', data: {} } })
    expect(s.backup.state).toBe('copying')
    expect(s.backup.pause).toBeNull()
  })
})

describe('reducer — finished event', () => {
  it('moves to done with the report for a completed outcome', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    s = reducer(s, { type: 'sse', event: { type: 'finished', data: report } })
    expect(s.backup.state).toBe('done')
    expect(s.backup.report).toEqual(report)
    expect(isRunning(s)).toBe(false)
  })

  it('maps a cancelled outcome to the cancelled state', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    s = reducer(s, { type: 'sse', event: { type: 'finished', data: { ...report, outcome: 'cancelled' } } })
    expect(s.backup.state).toBe('cancelled')
  })

  it('maps a stopped outcome to the stopped state', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    s = reducer(s, {
      type: 'sse',
      event: { type: 'finished', data: { ...report, outcome: 'stopped', stop_reason: 'drive_removed' } },
    })
    expect(s.backup.state).toBe('stopped')
    expect(s.backup.report?.stop_reason).toBe('drive_removed')
  })
})

describe('reducer — file_failed event', () => {
  it('increments the failed count on live progress', () => {
    let s = reducer(initialState(), { type: 'sse', event: { type: 'status', data: copyingStatus } })
    s = reducer(s, {
      type: 'sse',
      event: { type: 'file_failed', data: { path: '/DCIM/x.HEIC', reason: 'short read' } },
    })
    expect(s.backup.progress?.failed_files).toBe(1)
  })
})

describe('reducer — UI-local actions', () => {
  it('selects a drive and clears stale preflight', () => {
    let s = reducer(initialState(), { type: 'preflightResult', preflight: okPreflight })
    s = reducer(s, { type: 'selectDrive', drive: 'F:\\' })
    expect(s.selectedDrive).toBe('F:\\')
    expect(s.preflight).toBeNull()
  })

  it('tracks preflight loading and result', () => {
    let s = reducer(initialState(), { type: 'preflightStart' })
    expect(s.preflightLoading).toBe(true)
    s = reducer(s, { type: 'preflightResult', preflight: okPreflight })
    expect(s.preflightLoading).toBe(false)
    expect(s.preflight).toEqual(okPreflight)
  })
})

describe('canStartBackup', () => {
  it('is true with ready device, selected drive and a clean preflight', () => {
    const s = withState({ device: readyDevice, selectedDrive: 'F:\\', preflight: okPreflight })
    expect(canStartBackup(s)).toBe(true)
  })

  it('is false without a ready device', () => {
    const s = withState({ device: lockedDevice, selectedDrive: 'F:\\', preflight: okPreflight })
    expect(canStartBackup(s)).toBe(false)
  })

  it('is false without a selected drive', () => {
    const s = withState({ device: readyDevice, selectedDrive: null, preflight: okPreflight })
    expect(canStartBackup(s)).toBe(false)
  })

  it('is false when preflight has blockers', () => {
    const s = withState({ device: readyDevice, selectedDrive: 'F:\\', preflight: blockedPreflight })
    expect(canStartBackup(s)).toBe(false)
  })

  it('is false while a backup is running', () => {
    const s = withState({
      device: readyDevice,
      selectedDrive: 'F:\\',
      preflight: okPreflight,
      backup: copyingStatus,
    })
    expect(canStartBackup(s)).toBe(false)
  })
})
