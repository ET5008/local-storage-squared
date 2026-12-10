import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, it, expect, vi } from 'vitest'
import ReportView from './ReportView'
import type { ReportObject } from '../api/types'

const completed: ReportObject = {
  run_id: 17,
  outcome: 'completed',
  started_at: '2026-12-07T03:14:00Z',
  ended_at: '2026-12-07T03:15:01Z',
  duration_seconds: 61.4,
  copied: 411,
  skipped: 9856,
  duplicates: 3,
  failed: 1,
  bytes: 1_829_000_000,
  failed_files: [{ path: '/DCIM/IMG_0001.HEIC', reason: 'hash mismatch after 3 retries' }],
  stop_reason: null,
  remaining_count: 0,
  remaining_bytes: 0,
  warnings: [{ code: 'placeholders', message: '3 iCloud placeholders were skipped.', count: 3 }],
  log_path: 'E:\\PhoneBackup\\.local-storage-squared\\logs\\2026-12-07_0315.log',
  source: 'afc',
}

describe('ReportView', () => {
  it('renders all report fields for a completed run', () => {
    render(<ReportView report={completed} />)
    expect(screen.getByText('Completed')).toBeInTheDocument()
    expect(screen.getByText('411')).toBeInTheDocument() // copied
    expect(screen.getByText('9,856')).toBeInTheDocument() // skipped
    expect(screen.getByText('3')).toBeInTheDocument() // duplicates
    expect(screen.getByText('1')).toBeInTheDocument() // failed
    expect(screen.getByText('1.8 GB')).toBeInTheDocument() // bytes
    expect(screen.getByText('1m 01s')).toBeInTheDocument() // duration
    expect(screen.getByText('afc')).toBeInTheDocument() // source
  })

  it('renders the log path', () => {
    render(<ReportView report={completed} />)
    expect(
      screen.getByText('E:\\PhoneBackup\\.local-storage-squared\\logs\\2026-12-07_0315.log'),
    ).toBeInTheDocument()
  })

  it('renders the failed-files list', () => {
    render(<ReportView report={completed} />)
    expect(screen.getByText('/DCIM/IMG_0001.HEIC')).toBeInTheDocument()
    expect(screen.getByText('hash mismatch after 3 retries')).toBeInTheDocument()
  })

  it('renders warnings', () => {
    render(<ReportView report={completed} />)
    expect(screen.getByText('3 iCloud placeholders were skipped.')).toBeInTheDocument()
  })

  it('renders a stopped run with stop reason, remaining count and bytes', () => {
    render(
      <ReportView
        report={{
          ...completed,
          outcome: 'stopped',
          stop_reason: 'drive_removed',
          remaining_count: 42,
          remaining_bytes: 2_000_000_000,
        }}
      />,
    )
    expect(screen.getByText('Stopped')).toBeInTheDocument()
    expect(
      screen.getByText(/The drive was removed\. 42 files \(2 GB\) were not copied\./),
    ).toBeInTheDocument()
  })

  it('renders a drive_full stopped run', () => {
    render(
      <ReportView
        report={{
          ...completed,
          outcome: 'stopped',
          stop_reason: 'drive_full',
          remaining_count: 10,
          remaining_bytes: 500_000_000,
        }}
      />,
    )
    expect(screen.getByText(/The drive is full\./)).toBeInTheDocument()
  })

  it('renders a cancelled run', () => {
    render(<ReportView report={{ ...completed, outcome: 'cancelled' }} />)
    expect(screen.getByText('Cancelled')).toBeInTheDocument()
  })

  it('calls onDone when the Done button is clicked', async () => {
    const onDone = vi.fn()
    render(<ReportView report={completed} onDone={onDone} />)
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(onDone).toHaveBeenCalledOnce()
  })
})
