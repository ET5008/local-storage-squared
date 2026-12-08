/**
 * MSW v2 handlers implementing the docs/api-contract.md contract.
 * Used by unit tests (Vitest + msw/node).
 */

import { http, HttpResponse } from 'msw'
import type {
  BackupStatusResponse,
  DeviceResponse,
  DrivesResponse,
  FakeDeviceRequest,
  FakeDriveRequest,
  FakeLibraryRequest,
  FakeResetRequest,
  FakeSpeedRequest,
  HealthResponse,
  PreflightRequest,
  PreflightResponse,
} from '../api/types'

// ---------------------------------------------------------------------------
// Mutable fake state (shared across all handlers in a test)
// ---------------------------------------------------------------------------

export interface FakeState {
  deviceState: DeviceResponse['state']
  drivePresent: boolean
  driveFilesystem: 'exFAT' | 'NTFS' | 'FAT32'
  driveFreeBytes: number
  backupStatus: BackupStatusResponse
}

export function makeDefaultFakeState(): FakeState {
  return {
    deviceState: 'ready',
    drivePresent: true,
    driveFilesystem: 'exFAT',
    driveFreeBytes: 400_000_000_000,
    backupStatus: {
      state: 'idle',
      run_id: null,
      drive: null,
      progress: null,
      pause: null,
      report: null,
    },
  }
}

// A reference so individual tests can mutate state between requests.
let fakeState: FakeState = makeDefaultFakeState()

export function resetFakeState(): void {
  fakeState = makeDefaultFakeState()
}

export function getFakeState(): FakeState {
  return fakeState
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function deviceResponse(): DeviceResponse {
  switch (fakeState.deviceState) {
    case 'ready':
      return {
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
    case 'locked':
      return {
        state: 'locked',
        message: 'iPhone is locked.',
        fix: 'Unlock the iPhone.',
        device: { id: null, name: null, source: 'afc', item_count: null, total_bytes: null },
      }
    case 'untrusted':
      return {
        state: 'untrusted',
        message: "This PC isn't trusted yet.",
        fix: 'Unlock the iPhone and tap Trust.',
        device: { id: null, name: null, source: 'afc', item_count: null, total_bytes: null },
      }
    case 'no_driver':
      return {
        state: 'no_driver',
        message: "Apple's device drivers are missing.",
        fix: 'Install Apple Devices from the Microsoft Store, then reconnect.',
        device: null,
      }
    case 'listing':
      return {
        state: 'listing',
        message: 'Reading the photo library…',
        fix: null,
        device: { id: '00008110-fake', name: "Alex's iPhone", source: 'afc', item_count: null, total_bytes: null },
      }
    case 'error':
      return {
        state: 'error',
        message: 'An unexpected error occurred.',
        fix: null,
        device: null,
      }
    default:
      return {
        state: 'none',
        message: 'No iPhone connected.',
        fix: 'Plug in the iPhone with a data cable.',
        device: null,
      }
  }
}

function preflightResponse(drive: string): PreflightResponse {
  return {
    drive,
    device_id: '00008110-fake',
    to_copy_count: 60,
    to_copy_bytes: 500_000_000,
    skip_count: 0,
    recopy_count: 0,
    free_bytes: fakeState.driveFreeBytes,
    required_bytes: 525_000_000,
    blockers:
      fakeState.driveFreeBytes < 525_000_000
        ? [{ code: 'low_space', message: 'Not enough free space.' }]
        : [],
    warnings: [],
    skipped_extensions: { '.aae': 5 },
  }
}

// ---------------------------------------------------------------------------
// Handlers
// ---------------------------------------------------------------------------

export const handlers = [
  // GET /api/health
  http.get('/api/health', () => {
    const body: HealthResponse = { version: '0.1.0', fake: true }
    return HttpResponse.json(body)
  }),

  // GET /api/device
  http.get('/api/device', () => {
    return HttpResponse.json(deviceResponse())
  }),

  // GET /api/drives
  http.get('/api/drives', () => {
    const body: DrivesResponse = {
      drives: fakeState.drivePresent
        ? [
            {
              root: 'F:\\',
              label: 'FAKEUSB',
              filesystem: fakeState.driveFilesystem,
              free_bytes: fakeState.driveFreeBytes,
              total_bytes: 500_000_000_000,
              known: false,
              last_backup_at: null,
              usable: fakeState.driveFilesystem !== 'FAT32',
              reason:
                fakeState.driveFilesystem === 'FAT32'
                  ? 'FAT32 does not support files over 4 GB.'
                  : null,
            },
          ]
        : [],
    }
    return HttpResponse.json(body)
  }),

  // POST /api/preflight
  http.post('/api/preflight', async ({ request }) => {
    const req = (await request.json()) as PreflightRequest
    if (fakeState.deviceState !== 'ready') {
      return HttpResponse.json(
        { error: { code: 'no_device', message: 'No ready device.' } },
        { status: 422 },
      )
    }
    return HttpResponse.json(preflightResponse(req.drive))
  }),

  // POST /api/backup
  http.post('/api/backup', async ({ request }) => {
    const _req = (await request.json()) as unknown
    void _req
    if (fakeState.backupStatus.state !== 'idle') {
      return HttpResponse.json(
        { error: { code: 'backup_running', message: 'A backup is already running.' } },
        { status: 409 },
      )
    }
    if (fakeState.deviceState !== 'ready') {
      return HttpResponse.json(
        { error: { code: 'no_device', message: 'No ready device.', fix: 'Connect iPhone.' } },
        { status: 422 },
      )
    }
    fakeState.backupStatus = {
      state: 'copying',
      run_id: 1,
      drive: 'F:\\',
      progress: {
        total_files: 60,
        done_files: 0,
        failed_files: 0,
        total_bytes: 500_000_000,
        done_bytes: 0,
        bytes_per_sec: 10_000_000,
        eta_seconds: 50,
        current_files: [],
      },
      pause: null,
      report: null,
    }
    return HttpResponse.json({ run_id: 1 }, { status: 202 })
  }),

  // POST /api/backup/cancel
  http.post('/api/backup/cancel', () => {
    if (fakeState.backupStatus.state === 'idle') {
      return HttpResponse.json(
        { error: { code: 'backup_running', message: 'No backup is running.' } },
        { status: 409 },
      )
    }
    fakeState.backupStatus = {
      state: 'idle',
      run_id: null,
      drive: null,
      progress: null,
      pause: null,
      report: null,
    }
    return HttpResponse.json({}, { status: 202 })
  }),

  // GET /api/backup
  http.get('/api/backup', () => {
    return HttpResponse.json(fakeState.backupStatus)
  }),

  // GET /api/runs/last
  http.get('/api/runs/last', () => {
    return HttpResponse.json(
      { error: { code: 'not_found', message: 'No previous run.' } },
      { status: 404 },
    )
  }),

  // -------------------------------------------------------------------------
  // Fake-mode routes
  // -------------------------------------------------------------------------

  http.post('/api/_fake/device', async ({ request }) => {
    const req = (await request.json()) as FakeDeviceRequest
    fakeState.deviceState = req.state
    return HttpResponse.json({})
  }),

  http.post('/api/_fake/drive', async ({ request }) => {
    const req = (await request.json()) as FakeDriveRequest
    fakeState.drivePresent = req.present
    if (req.filesystem !== null) fakeState.driveFilesystem = req.filesystem
    if (req.free_bytes !== null) fakeState.driveFreeBytes = req.free_bytes
    return HttpResponse.json({})
  }),

  http.post('/api/_fake/library', async ({ request }) => {
    const _req = (await request.json()) as FakeLibraryRequest
    void _req
    return HttpResponse.json({})
  }),

  http.post('/api/_fake/speed', async ({ request }) => {
    const _req = (await request.json()) as FakeSpeedRequest
    void _req
    return HttpResponse.json({})
  }),

  http.post('/api/_fake/reset', async ({ request }) => {
    const _req = (await request.json()) as FakeResetRequest
    void _req
    resetFakeState()
    return HttpResponse.json({})
  }),
]
