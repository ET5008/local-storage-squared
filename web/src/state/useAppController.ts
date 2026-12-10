import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { apiClient, ApiError, subscribeEvents } from '../api/client'
import type { DriveInfo } from '../api/types'
import {
  reducer,
  initialState,
  canStartBackup,
  isRunning,
  shouldPollDevice,
  type AppState,
} from './reducer'

const DEVICE_POLL_MS = 2000

export interface AppController {
  state: AppState
  drives: DriveInfo[]
  drivesLoading: boolean
  starting: boolean
  canceling: boolean
  actionError: string | null
  canStart: boolean
  running: boolean
  refreshDrives: () => void
  selectDrive: (root: string) => void
  startBackup: () => void
  cancelBackup: () => void
  dismissReport: () => void
}

/**
 * Owns all app state and side effects: the SSE subscription (which does the
 * initial GET /api/backup resync for recovery-after-reload), device polling
 * while idle, drive listing, preflight on drive selection, and the backup
 * start/cancel actions.
 *
 * All timers and the EventSource are cleaned up on unmount.
 */
export function useAppController(): AppController {
  const [state, dispatch] = useReducer(reducer, undefined, initialState)
  const [drives, setDrives] = useState<DriveInfo[]>([])
  const [drivesLoading, setDrivesLoading] = useState(false)
  const [starting, setStarting] = useState(false)
  const [canceling, setCanceling] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  // Keep the latest running/poll flags in refs so the poll loop isn't torn
  // down and rebuilt on every state change.
  const runningRef = useRef(false)
  runningRef.current = isRunning(state)

  // -------------------------------------------------------------------------
  // SSE subscription (with initial resync) — mount once.
  // -------------------------------------------------------------------------
  useEffect(() => {
    const sub = subscribeEvents({
      onEvent: (event) => {
        dispatch({ type: 'sse', event })
      },
    })
    return () => sub.close()
  }, [])

  // -------------------------------------------------------------------------
  // Device polling every 2 s while idle.
  // -------------------------------------------------------------------------
  const pollDevice = useCallback(async () => {
    try {
      const device = await apiClient.getDevice()
      dispatch({ type: 'sse', event: { type: 'device', data: device } })
    } catch {
      // Transient; the next tick retries.
    }
  }, [])

  useEffect(() => {
    if (!shouldPollDevice(state)) return
    // Poll immediately, then on an interval.
    void pollDevice()
    const id = setInterval(() => {
      void pollDevice()
    }, DEVICE_POLL_MS)
    return () => clearInterval(id)
    // Re-evaluate whenever we move in/out of a running state.
  }, [state, pollDevice])

  // -------------------------------------------------------------------------
  // Drive listing.
  // -------------------------------------------------------------------------
  const refreshDrives = useCallback(() => {
    setDrivesLoading(true)
    apiClient
      .getDrives()
      .then((res) => setDrives(res.drives))
      .catch(() => setDrives([]))
      .finally(() => setDrivesLoading(false))
  }, [])

  useEffect(() => {
    refreshDrives()
  }, [refreshDrives])

  // -------------------------------------------------------------------------
  // Preflight when a drive is selected (and the device is ready).
  // -------------------------------------------------------------------------
  const runPreflight = useCallback((drive: string) => {
    dispatch({ type: 'preflightStart' })
    apiClient
      .postPreflight({ drive })
      .then((preflight) => dispatch({ type: 'preflightResult', preflight }))
      .catch((err: unknown) => {
        dispatch({ type: 'preflightClear' })
        setActionError(err instanceof ApiError ? err.message : 'Pre-flight failed.')
      })
  }, [])

  const selectDrive = useCallback(
    (root: string) => {
      setActionError(null)
      dispatch({ type: 'selectDrive', drive: root })
      runPreflight(root)
    },
    [runPreflight],
  )

  // -------------------------------------------------------------------------
  // Start / cancel backup.
  // -------------------------------------------------------------------------
  const startBackup = useCallback(() => {
    if (!state.selectedDrive) return
    setStarting(true)
    setActionError(null)
    apiClient
      .postBackup({ drive: state.selectedDrive })
      .then(() => {
        // The status/progress SSE events drive the UI from here.
      })
      .catch((err: unknown) => {
        setActionError(err instanceof ApiError ? err.message : 'Could not start the backup.')
      })
      .finally(() => setStarting(false))
  }, [state.selectedDrive])

  const cancelBackup = useCallback(() => {
    setCanceling(true)
    apiClient
      .postBackupCancel()
      .catch((err: unknown) => {
        setActionError(err instanceof ApiError ? err.message : 'Could not cancel the backup.')
      })
      .finally(() => setCanceling(false))
  }, [])

  const dismissReport = useCallback(() => {
    // Return the UI to idle locally; the server is already idle after a run.
    dispatch({
      type: 'sse',
      event: {
        type: 'status',
        data: { state: 'idle', run_id: null, drive: null, progress: null, pause: null, report: null },
      },
    })
    dispatch({ type: 'preflightClear' })
  }, [])

  return {
    state,
    drives,
    drivesLoading,
    starting,
    canceling,
    actionError,
    canStart: canStartBackup(state),
    running: isRunning(state),
    refreshDrives,
    selectDrive,
    startBackup,
    cancelBackup,
    dismissReport,
  }
}
