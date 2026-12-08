/**
 * Unit tests for web/src/api/client.ts
 *
 * Tests:
 *  - Each route returns the expected shape
 *  - Non-2xx JSON → ApiError with code/message/fix
 *  - SSE subscribeEvents: initial resync + event delivery + reconnect on drop
 */

import { describe, it, expect, vi, afterEach } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from '../test/msw-server'
import { getFakeState } from '../test/msw-handlers'
import { apiClient, ApiError, subscribeEvents } from './client'
import type { BackupStatusResponse, SseEvent } from './types'

// ---------------------------------------------------------------------------
// Helper: build a minimal EventSource mock
// ---------------------------------------------------------------------------

type EventHandler = (event: Event) => void

interface FakeEventSourceInstance {
  url: string
  onerror: EventHandler | null
  listeners: Map<string, EventHandler[]>
  addEventListener(type: string, handler: EventHandler): void
  dispatchEvent(type: string, data: string): void
  triggerError(): void
  close(): void
  readyState: number
}

function makeFakeEventSourceCtor(instances: FakeEventSourceInstance[]) {
  class FakeEventSource implements FakeEventSourceInstance {
    url: string
    onerror: EventHandler | null = null
    listeners: Map<string, EventHandler[]> = new Map()
    readyState = 1 // OPEN

    constructor(url: string) {
      this.url = url
      instances.push(this)
    }

    addEventListener(type: string, handler: EventHandler): void {
      const list = this.listeners.get(type) ?? []
      list.push(handler)
      this.listeners.set(type, list)
    }

    dispatchEvent(type: string, data: string): void {
      const event = Object.assign(new Event(type), { data }) as MessageEvent
      const list = this.listeners.get(type) ?? []
      for (const h of list) h(event)
    }

    triggerError(): void {
      this.onerror?.(new Event('error'))
    }

    close(): void {
      this.readyState = 2 // CLOSED
    }
  }
  return FakeEventSource as unknown as typeof EventSource
}

// ---------------------------------------------------------------------------
// GET /api/health
// ---------------------------------------------------------------------------

describe('apiClient.getHealth', () => {
  it('returns version and fake flag', async () => {
    const result = await apiClient.getHealth()
    expect(result.version).toBe('0.1.0')
    expect(result.fake).toBe(true)
  })
})

// ---------------------------------------------------------------------------
// GET /api/device
// ---------------------------------------------------------------------------

describe('apiClient.getDevice', () => {
  it('returns device state ready with device info', async () => {
    const result = await apiClient.getDevice()
    expect(result.state).toBe('ready')
    expect(result.device).not.toBeNull()
    expect(result.device?.name).toBe("Alex's iPhone")
  })

  it('returns none state when device is none', async () => {
    server.use(
      http.get('/api/device', () =>
        HttpResponse.json({
          state: 'none',
          message: 'No iPhone connected.',
          fix: 'Plug in the iPhone with a data cable.',
          device: null,
        }),
      ),
    )
    const result = await apiClient.getDevice()
    expect(result.state).toBe('none')
    expect(result.device).toBeNull()
  })

  it('returns a partial device with null id/name when locked', async () => {
    await apiClient.fakeSetDevice({ state: 'locked' })
    const result = await apiClient.getDevice()
    expect(result.state).toBe('locked')
    expect(result.device).not.toBeNull()
    expect(result.device?.id).toBeNull()
    expect(result.device?.name).toBeNull()
    expect(result.device?.source).toBe('afc')
  })
})

// ---------------------------------------------------------------------------
// GET /api/drives
// ---------------------------------------------------------------------------

describe('apiClient.getDrives', () => {
  it('returns drives array', async () => {
    const result = await apiClient.getDrives()
    expect(Array.isArray(result.drives)).toBe(true)
    expect(result.drives.length).toBeGreaterThan(0)
    const drive = result.drives[0]
    expect(drive.root).toBe('F:\\')
    expect(drive.filesystem).toBe('exFAT')
    expect(drive.usable).toBe(true)
  })
})

// ---------------------------------------------------------------------------
// POST /api/preflight
// ---------------------------------------------------------------------------

describe('apiClient.postPreflight', () => {
  it('returns preflight response with counts and no blockers', async () => {
    const result = await apiClient.postPreflight({ drive: 'F:\\' })
    expect(result.drive).toBe('F:\\')
    expect(result.to_copy_count).toBe(60)
    expect(result.blockers).toHaveLength(0)
  })

  it('returns blockers when drive is low on space', async () => {
    server.use(
      http.post('/api/preflight', async ({ request }) => {
        const req = (await request.json()) as { drive: string }
        return HttpResponse.json({
          drive: req.drive,
          device_id: '00008110-fake',
          to_copy_count: 60,
          to_copy_bytes: 500_000_000,
          skip_count: 0,
          recopy_count: 0,
          free_bytes: 100_000,
          required_bytes: 525_000_000,
          blockers: [{ code: 'low_space', message: 'Not enough free space.' }],
          warnings: [],
          skipped_extensions: {},
        })
      }),
    )
    const result = await apiClient.postPreflight({ drive: 'F:\\' })
    expect(result.blockers[0].code).toBe('low_space')
  })
})

// ---------------------------------------------------------------------------
// POST /api/backup
// ---------------------------------------------------------------------------

describe('apiClient.postBackup', () => {
  it('returns run_id on 202', async () => {
    const result = await apiClient.postBackup({ drive: 'F:\\' })
    expect(result.run_id).toBe(1)
  })

  it('throws ApiError with backup_running code on 409', async () => {
    server.use(
      http.post('/api/backup', () =>
        HttpResponse.json(
          { error: { code: 'backup_running', message: 'A backup is already running.' } },
          { status: 409 },
        ),
      ),
    )
    await expect(apiClient.postBackup({ drive: 'F:\\' })).rejects.toThrow(ApiError)
    await expect(apiClient.postBackup({ drive: 'F:\\' })).rejects.toMatchObject({
      code: 'backup_running',
      message: 'A backup is already running.',
    })
  })
})

// ---------------------------------------------------------------------------
// Error shape mapping (non-2xx JSON → ApiError with code/message/fix)
// ---------------------------------------------------------------------------

describe('ApiError mapping', () => {
  it('maps code and message from error body', async () => {
    server.use(
      http.get('/api/device', () =>
        HttpResponse.json(
          {
            error: {
              code: 'device_locked',
              message: 'iPhone is locked.',
              fix: 'Unlock the iPhone.',
            },
          },
          { status: 403 },
        ),
      ),
    )
    let caught: unknown
    try {
      await apiClient.getDevice()
    } catch (e) {
      caught = e
    }
    expect(caught).toBeInstanceOf(ApiError)
    const err = caught as ApiError
    expect(err.code).toBe('device_locked')
    expect(err.message).toBe('iPhone is locked.')
    expect(err.fix).toBe('Unlock the iPhone.')
  })

  it('maps code without fix when fix is absent', async () => {
    server.use(
      http.get('/api/health', () =>
        HttpResponse.json(
          { error: { code: 'internal', message: 'Something broke.' } },
          { status: 500 },
        ),
      ),
    )
    let caught: unknown
    try {
      await apiClient.getHealth()
    } catch (e) {
      caught = e
    }
    expect(caught).toBeInstanceOf(ApiError)
    const err = caught as ApiError
    expect(err.code).toBe('internal')
    expect(err.fix).toBeUndefined()
  })

  it('throws ApiError with internal code on non-JSON error body', async () => {
    server.use(
      http.get('/api/health', () =>
        new HttpResponse('Internal Server Error', { status: 500 }),
      ),
    )
    let caught: unknown
    try {
      await apiClient.getHealth()
    } catch (e) {
      caught = e
    }
    expect(caught).toBeInstanceOf(ApiError)
    const err = caught as ApiError
    expect(err.code).toBe('internal')
  })
})

// ---------------------------------------------------------------------------
// GET /api/backup status snapshot
// ---------------------------------------------------------------------------

describe('apiClient.getBackupStatus', () => {
  it('returns idle state when no backup is running', async () => {
    const result = await apiClient.getBackupStatus()
    expect(result.state).toBe('idle')
    expect(result.progress).toBeNull()
  })

  it('returns copying state with progress', async () => {
    const copying: BackupStatusResponse = {
      state: 'copying',
      run_id: 42,
      drive: 'F:\\',
      progress: {
        total_files: 60,
        done_files: 20,
        failed_files: 0,
        total_bytes: 500_000_000,
        done_bytes: 166_000_000,
        bytes_per_sec: 10_000_000,
        eta_seconds: 33,
        current_files: ['/DCIM/IMG_001.heic'],
      },
      pause: null,
      report: null,
    }
    server.use(http.get('/api/backup', () => HttpResponse.json(copying)))
    const result = await apiClient.getBackupStatus()
    expect(result.state).toBe('copying')
    expect(result.progress?.done_files).toBe(20)
  })
})

// ---------------------------------------------------------------------------
// POST /api/backup/cancel
// ---------------------------------------------------------------------------

describe('apiClient.postBackupCancel', () => {
  it('returns empty object on 202', async () => {
    // First start a backup so cancel works
    server.use(
      http.post('/api/backup/cancel', () => HttpResponse.json({}, { status: 202 })),
    )
    const result = await apiClient.postBackupCancel()
    expect(result).toEqual({})
  })

  it('throws ApiError on 409 when nothing is running', async () => {
    server.use(
      http.post('/api/backup/cancel', () =>
        HttpResponse.json(
          { error: { code: 'backup_running', message: 'No backup is running.' } },
          { status: 409 },
        ),
      ),
    )
    await expect(apiClient.postBackupCancel()).rejects.toBeInstanceOf(ApiError)
  })
})

// ---------------------------------------------------------------------------
// GET /api/runs/last
// ---------------------------------------------------------------------------

describe('apiClient.getLastRun', () => {
  it('throws ApiError with not_found code on 404', async () => {
    let caught: unknown
    try {
      await apiClient.getLastRun('F:\\')
    } catch (e) {
      caught = e
    }
    expect(caught).toBeInstanceOf(ApiError)
    expect((caught as ApiError).code).toBe('not_found')
  })

  it('returns report when a run exists', async () => {
    server.use(
      http.get('/api/runs/last', () =>
        HttpResponse.json({
          run_id: 7,
          outcome: 'completed',
          started_at: '2026-12-07T03:00:00Z',
          ended_at: '2026-12-07T03:01:00Z',
          duration_seconds: 60,
          copied: 55,
          skipped: 5,
          duplicates: 0,
          failed: 0,
          bytes: 400_000_000,
          failed_files: [],
          stop_reason: null,
          remaining_count: 0,
          remaining_bytes: 0,
          warnings: [],
          log_path: 'F:\\PhoneBackup\\.local-storage-squared\\logs\\2026-12-07_0300.log',
          source: 'afc',
        }),
      ),
    )
    const result = await apiClient.getLastRun('F:\\')
    expect(result.run_id).toBe(7)
    expect(result.outcome).toBe('completed')
  })
})

// ---------------------------------------------------------------------------
// Fake-mode routes
// ---------------------------------------------------------------------------

describe('fake-mode routes', () => {
  it('fakeSetDevice updates the fake state', async () => {
    // The MSW handler updates fakeState
    await apiClient.fakeSetDevice({ state: 'locked' })
    expect(getFakeState().deviceState).toBe('locked')
  })

  it('fakeReset restores defaults', async () => {
    await apiClient.fakeSetDevice({ state: 'locked' })
    await apiClient.fakeReset({})
    expect(getFakeState().deviceState).toBe('ready')
  })

  it('fakeSetDrive removes the drive', async () => {
    await apiClient.fakeSetDrive({ present: false, free_bytes: null, filesystem: null })
    const drives = await apiClient.getDrives()
    expect(drives.drives).toHaveLength(0)
  })
})

// ---------------------------------------------------------------------------
// subscribeEvents — initial resync and event delivery
// ---------------------------------------------------------------------------

describe('subscribeEvents', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('delivers a synthetic status event from the initial resync', async () => {
    const esInstances: FakeEventSourceInstance[] = []
    const FakeES = makeFakeEventSourceCtor(esInstances)

    const received: SseEvent[] = []
    const sub = subscribeEvents({
      onEvent: (e) => received.push(e),
      EventSourceCtor: FakeES,
      initialBackoff: 50,
    })

    // Wait for the initial fetch and EventSource setup
    await new Promise<void>((resolve) => setTimeout(resolve, 50))

    expect(received.length).toBeGreaterThanOrEqual(1)
    expect(received[0].type).toBe('status')
    expect(received[0].data).toMatchObject({ state: 'idle' })

    sub.close()
  })

  it('delivers SSE events from the stream', async () => {
    const esInstances: FakeEventSourceInstance[] = []
    const FakeES = makeFakeEventSourceCtor(esInstances)

    const received: SseEvent[] = []
    const sub = subscribeEvents({
      onEvent: (e) => received.push(e),
      EventSourceCtor: FakeES,
      initialBackoff: 50,
    })

    // Wait for initial setup
    await new Promise<void>((resolve) => setTimeout(resolve, 50))

    // Simulate a ping event from the server
    const es = esInstances[0]
    expect(es).toBeDefined()
    es.dispatchEvent('ping', '{}')

    expect(received.some((e) => e.type === 'ping')).toBe(true)

    sub.close()
  })

  it('resyncs via GET /api/backup after a connection drop', async () => {
    vi.useFakeTimers()
    const esInstances: FakeEventSourceInstance[] = []
    const FakeES = makeFakeEventSourceCtor(esInstances)

    const received: SseEvent[] = []
    const errors: Error[] = []
    const sub = subscribeEvents({
      onEvent: (e) => received.push(e),
      onError: (e) => errors.push(e),
      EventSourceCtor: FakeES,
      initialBackoff: 100,
      maxBackoff: 200,
    })

    // Allow the first async resync + EventSource creation to run
    await vi.runAllTimersAsync()

    const firstStatusCount = received.filter((e) => e.type === 'status').length
    expect(firstStatusCount).toBeGreaterThanOrEqual(1)

    // Simulate connection drop
    const es = esInstances[0]
    es.triggerError()

    // Advance timers past the initial backoff (100ms); this fires the
    // reconnect timer and flushes the microtasks for the async resync fetch.
    await vi.advanceTimersByTimeAsync(200)
    // Flush any remaining pending microtasks (resync fetch + EventSource setup).
    await vi.advanceTimersByTimeAsync(0)

    // A second EventSource should have been created after the reconnect
    expect(esInstances.length).toBeGreaterThanOrEqual(2)
    // A second status event should have been delivered (the resync)
    const totalStatusCount = received.filter((e) => e.type === 'status').length
    expect(totalStatusCount).toBeGreaterThan(firstStatusCount)

    sub.close()
    vi.useRealTimers()
  })

  it('stops reconnecting after close() is called', async () => {
    vi.useFakeTimers()
    const esInstances: FakeEventSourceInstance[] = []
    const FakeES = makeFakeEventSourceCtor(esInstances)

    const sub = subscribeEvents({
      onEvent: () => {},
      EventSourceCtor: FakeES,
      initialBackoff: 100,
    })

    await vi.runAllTimersAsync()
    sub.close()

    const countBefore = esInstances.length

    // Trigger reconnect timer advance - should not create new instances
    await vi.advanceTimersByTimeAsync(500)
    // Flush any remaining pending microtasks to be sure nothing reconnects.
    await vi.advanceTimersByTimeAsync(0)

    expect(esInstances.length).toBe(countBefore)
    vi.useRealTimers()
  })
})
