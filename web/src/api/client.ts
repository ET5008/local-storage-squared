/**
 * Typed fetch client for the local-storage-squared API.
 * All /api/* routes as per docs/api-contract.md.
 */

import type {
  ApiErrorBody,
  ApiErrorResponse,
  BackupCancelResponse,
  BackupRequest,
  BackupStartResponse,
  BackupStatusResponse,
  DeviceResponse,
  DrivesResponse,
  FakeDeviceRequest,
  FakeDriveRequest,
  FakeLibraryRequest,
  FakeResetRequest,
  FakeSpeedRequest,
  HealthResponse,
  LastRunResponse,
  PreflightRequest,
  PreflightResponse,
  SseEvent,
  SseEventType,
} from './types'

// ---------------------------------------------------------------------------
// ApiError
// ---------------------------------------------------------------------------

export class ApiError extends Error {
  readonly code: ApiErrorBody['code']
  readonly fix: string | undefined

  constructor(body: ApiErrorBody) {
    super(body.message)
    this.name = 'ApiError'
    this.code = body.code
    this.fix = body.fix
  }
}

// ---------------------------------------------------------------------------
// Low-level fetch helper
// ---------------------------------------------------------------------------

async function apiFetch<T>(
  url: string,
  options?: RequestInit,
): Promise<T> {
  const res = await fetch(url, options)
  if (!res.ok) {
    let errorBody: ApiErrorBody | null = null
    try {
      const json = (await res.json()) as ApiErrorResponse
      errorBody = json.error ?? null
    } catch {
      // non-JSON error body
    }
    if (errorBody) {
      throw new ApiError(errorBody)
    }
    throw new ApiError({
      code: 'internal',
      message: `HTTP ${res.status} ${res.statusText}`,
    })
  }
  return res.json() as Promise<T>
}

function jsonPost<T>(url: string, body: unknown): Promise<T> {
  return apiFetch<T>(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

// ---------------------------------------------------------------------------
// API client object
// ---------------------------------------------------------------------------

export const apiClient = {
  // GET /api/health
  getHealth(): Promise<HealthResponse> {
    return apiFetch<HealthResponse>('/api/health')
  },

  // GET /api/device
  getDevice(): Promise<DeviceResponse> {
    return apiFetch<DeviceResponse>('/api/device')
  },

  // GET /api/drives
  getDrives(): Promise<DrivesResponse> {
    return apiFetch<DrivesResponse>('/api/drives')
  },

  // POST /api/preflight
  postPreflight(req: PreflightRequest): Promise<PreflightResponse> {
    return jsonPost<PreflightResponse>('/api/preflight', req)
  },

  // POST /api/backup
  postBackup(req: BackupRequest): Promise<BackupStartResponse> {
    return jsonPost<BackupStartResponse>('/api/backup', req)
  },

  // POST /api/backup/cancel
  postBackupCancel(): Promise<BackupCancelResponse> {
    return jsonPost<BackupCancelResponse>('/api/backup/cancel', {})
  },

  // GET /api/backup
  getBackupStatus(): Promise<BackupStatusResponse> {
    return apiFetch<BackupStatusResponse>('/api/backup')
  },

  // GET /api/runs/last?drive=<drive>
  getLastRun(drive: string): Promise<LastRunResponse> {
    return apiFetch<LastRunResponse>(
      `/api/runs/last?drive=${encodeURIComponent(drive)}`,
    )
  },

  // -------------------------------------------------------------------------
  // Fake-mode routes (LSS_FAKE=1 only)
  // -------------------------------------------------------------------------

  fakeSetDevice(req: FakeDeviceRequest): Promise<Record<string, never>> {
    return jsonPost<Record<string, never>>('/api/_fake/device', req)
  },

  fakeSetDrive(req: FakeDriveRequest): Promise<Record<string, never>> {
    return jsonPost<Record<string, never>>('/api/_fake/drive', req)
  },

  fakeSetLibrary(req: FakeLibraryRequest): Promise<Record<string, never>> {
    return jsonPost<Record<string, never>>('/api/_fake/library', req)
  },

  fakeSetSpeed(req: FakeSpeedRequest): Promise<Record<string, never>> {
    return jsonPost<Record<string, never>>('/api/_fake/speed', req)
  },

  fakeReset(req: FakeResetRequest): Promise<Record<string, never>> {
    return jsonPost<Record<string, never>>('/api/_fake/reset', req)
  },
}

// ---------------------------------------------------------------------------
// SSE subscription with auto-reconnect
// ---------------------------------------------------------------------------

export interface SseSubscription {
  /** Stop listening and close the connection. */
  close(): void
}

export interface SubscribeEventsOptions {
  /** Called with each strongly-typed SSE event. */
  onEvent: (event: SseEvent) => void
  /** Called when an error occurs (but the subscription will retry). */
  onError?: (err: Error) => void
  /**
   * Initial backoff in ms. Doubles on each reconnect attempt up to `maxBackoff`.
   * Default: 1000.
   */
  initialBackoff?: number
  /**
   * Maximum backoff in ms. Default: 30000.
   */
  maxBackoff?: number
  /**
   * Injected EventSource constructor for testing. Defaults to the global EventSource.
   */
  EventSourceCtor?: typeof EventSource
}

/**
 * Subscribe to GET /api/events with auto-reconnect.
 *
 * On first connect (and after each reconnect) the client does an initial
 * GET /api/backup resync and delivers the result as a synthetic `status`
 * event before the SSE stream begins, so callers always have a fresh
 * snapshot.
 *
 * Returns an object with a `close()` method to stop listening.
 */
export function subscribeEvents(opts: SubscribeEventsOptions): SseSubscription {
  const {
    onEvent,
    onError,
    initialBackoff = 1000,
    maxBackoff = 30000,
    EventSourceCtor = EventSource,
  } = opts

  let closed = false
  let es: EventSource | null = null
  let backoff = initialBackoff
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null

  async function resyncAndListen(): Promise<void> {
    if (closed) return

    // Resync: fetch the current backup status snapshot before attaching SSE.
    try {
      const snapshot = await apiClient.getBackupStatus()
      if (closed) return
      onEvent({ type: 'status', data: snapshot })
    } catch (err) {
      if (closed) return
      onError?.(err instanceof Error ? err : new Error(String(err)))
      scheduleReconnect()
      return
    }

    // Open the SSE stream.
    es = new EventSourceCtor('/api/events')

    const eventTypes: SseEventType[] = [
      'status',
      'progress',
      'paused',
      'resumed',
      'file_failed',
      'source_switched',
      'finished',
      'device',
      'ping',
    ]

    for (const type of eventTypes) {
      es.addEventListener(type, (raw: Event) => {
        if (closed) return
        try {
          const msgEvent = raw as MessageEvent<string>
          const data = JSON.parse(msgEvent.data) as SseEvent['data']
          // Build a discriminated union event by attaching the type.
          onEvent({ type, data } as SseEvent)
          // Successful message resets the backoff.
          backoff = initialBackoff
        } catch (err) {
          onError?.(err instanceof Error ? err : new Error(String(err)))
        }
      })
    }

    es.onerror = () => {
      if (closed) return
      es?.close()
      es = null
      onError?.(new Error('SSE connection lost'))
      scheduleReconnect()
    }
  }

  function scheduleReconnect(): void {
    if (closed) return
    reconnectTimer = setTimeout(() => {
      backoff = Math.min(backoff * 2, maxBackoff)
      void resyncAndListen()
    }, backoff)
  }

  // Start immediately.
  void resyncAndListen()

  return {
    close() {
      closed = true
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer)
        reconnectTimer = null
      }
      es?.close()
      es = null
    },
  }
}
