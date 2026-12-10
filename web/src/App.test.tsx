import { render, screen, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import App from './App'
import { server } from './test/msw-server'
import { getFakeState } from './test/msw-handlers'
import type { BackupStatusResponse } from './api/types'

// ---------------------------------------------------------------------------
// A minimal EventSource stub so jsdom doesn't throw when the client opens the
// SSE stream. It never emits; the UI is driven purely by the initial
// GET /api/backup resync the client performs before attaching the stream and
// by the 2 s device poll. This is enough to exercise recovery-after-reload.
// ---------------------------------------------------------------------------

class StubEventSource {
  url: string
  onerror: ((this: EventSource, ev: Event) => void) | null = null
  constructor(url: string) {
    this.url = url
  }
  addEventListener(): void {
    /* no events emitted in this stub */
  }
  close(): void {
    /* nothing to tear down */
  }
}

beforeEach(() => {
  vi.stubGlobal('EventSource', StubEventSource)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('App — idle flow', () => {
  it('shows the ready device and its library stats after the initial poll', async () => {
    render(<App />)
    // Device poll resolves to the default ready device.
    expect(await screen.findByText("Alex's iPhone")).toBeInTheDocument()
    expect(screen.getByText('iPhone is ready.')).toBeInTheDocument()
  })

  it('disables Back up until a drive is selected', async () => {
    render(<App />)
    await screen.findByText("Alex's iPhone")
    expect(screen.getByRole('button', { name: 'Start backup' })).toBeDisabled()
    expect(screen.getByText('Select a USB drive to back up to.')).toBeInTheDocument()
  })
})

describe('App — recovery after reload', () => {
  it('recovers a mid-run backup from the initial GET /api/backup resync', async () => {
    // Simulate that the server already has a backup in progress (as if the
    // page was reloaded mid-run). The client's SSE resync does GET /api/backup
    // on connect and emits a synthetic `status` event.
    const running: BackupStatusResponse = {
      state: 'copying',
      run_id: 17,
      drive: 'F:\\',
      progress: {
        total_files: 412,
        done_files: 120,
        failed_files: 0,
        total_bytes: 1_830_000_000,
        done_bytes: 915_000_000,
        bytes_per_sec: 36_000_000,
        eta_seconds: 36,
        current_files: ['/DCIM/115APPLE/IMG_5899.MOV'],
      },
      pause: null,
      report: null,
    }
    getFakeState().backupStatus = running

    render(<App />)

    // The progress view should appear with the recovered progress, not the
    // idle device/drive picker.
    const progressBar = await screen.findByRole('progressbar', { name: 'Backup progress' })
    expect(progressBar).toHaveAttribute('aria-valuenow', '50')
    expect(screen.getByText(/120 of 412 files/)).toBeInTheDocument()
    expect(screen.getByText('/DCIM/115APPLE/IMG_5899.MOV')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
    // No drive picker while running.
    expect(screen.queryByText('Backup drive')).not.toBeInTheDocument()
  })

  it('recovers a paused run showing the pause banner', async () => {
    getFakeState().backupStatus = {
      state: 'paused',
      run_id: 17,
      drive: 'F:\\',
      progress: {
        total_files: 412,
        done_files: 200,
        failed_files: 0,
        total_bytes: 1_830_000_000,
        done_bytes: 1_000_000_000,
        bytes_per_sec: 0,
        eta_seconds: 0,
        current_files: [],
      },
      pause: { reason: 'phone_disconnected', message: 'Reconnect and unlock the iPhone.' },
      report: null,
    }

    render(<App />)
    expect(await screen.findByText('Reconnect and unlock the iPhone.')).toBeInTheDocument()
    expect(screen.getByText('Backup paused')).toBeInTheDocument()
  })

  it('recovers a finished run showing the report', async () => {
    getFakeState().backupStatus = {
      state: 'done',
      run_id: 17,
      drive: 'F:\\',
      progress: null,
      pause: null,
      report: {
        run_id: 17,
        outcome: 'completed',
        started_at: '2026-12-07T03:14:00Z',
        ended_at: '2026-12-07T03:15:01Z',
        duration_seconds: 61.4,
        copied: 411,
        skipped: 9856,
        duplicates: 3,
        failed: 0,
        bytes: 1_829_000_000,
        failed_files: [],
        stop_reason: null,
        remaining_count: 0,
        remaining_bytes: 0,
        warnings: [],
        log_path: 'F:\\PhoneBackup\\.local-storage-squared\\logs\\2026-12-07_0315.log',
        source: 'afc',
      },
    }

    render(<App />)
    const report = await screen.findByRole('region', { name: 'Backup report' })
    expect(within(report).getByText('Completed')).toBeInTheDocument()
    expect(within(report).getByText('411')).toBeInTheDocument()
  })
})

// Keep server state clean between files.
afterEach(() => server.resetHandlers())
