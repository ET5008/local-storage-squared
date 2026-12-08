import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, it, expect, vi } from 'vitest'
import ProgressView from './ProgressView'
import type { BackupProgress } from '../api/types'

const progress: BackupProgress = {
  total_files: 412,
  done_files: 120,
  failed_files: 0,
  total_bytes: 1_830_000_000,
  done_bytes: 915_000_000,
  bytes_per_sec: 36_000_000,
  eta_seconds: 36,
  current_files: ['/DCIM/115APPLE/IMG_5899.MOV'],
}

describe('ProgressView', () => {
  it('renders the progressbar at the right percentage', () => {
    render(<ProgressView progress={progress} phase="Copying" onCancel={vi.fn()} />)
    const bar = screen.getByRole('progressbar', { name: 'Backup progress' })
    expect(bar).toHaveAttribute('aria-valuenow', '50')
  })

  it('renders files, bytes, speed, ETA and the current file', () => {
    render(<ProgressView progress={progress} phase="Copying" onCancel={vi.fn()} />)
    expect(screen.getByText(/120 of 412 files/)).toBeInTheDocument()
    // The rate line is split across spans; match on the element's text content.
    const rate = screen.getByText(
      (_content, el) => el?.textContent === '36 MB/s · about 36s left',
    )
    expect(rate).toBeInTheDocument()
    expect(screen.getByText('/DCIM/115APPLE/IMG_5899.MOV')).toBeInTheDocument()
  })

  it('renders the phase heading', () => {
    render(<ProgressView progress={progress} phase="Preparing" onCancel={vi.fn()} />)
    expect(screen.getByRole('heading', { name: 'Preparing' })).toBeInTheDocument()
  })

  it('shows failed count when there are failures', () => {
    render(
      <ProgressView
        progress={{ ...progress, failed_files: 2 }}
        phase="Copying"
        onCancel={vi.fn()}
      />,
    )
    expect(screen.getByText(/2 failed/)).toBeInTheDocument()
  })

  it('summarises multiple current files', () => {
    render(
      <ProgressView
        progress={{ ...progress, current_files: ['/a.MOV', '/b.HEIC', '/c.JPG'] }}
        phase="Copying"
        onCancel={vi.fn()}
      />,
    )
    expect(screen.getByText('/a.MOV (+2 more)')).toBeInTheDocument()
  })

  it('renders a Starting state when progress is null', () => {
    render(<ProgressView progress={null} phase="Preparing" onCancel={vi.fn()} />)
    expect(screen.getByText('Starting…')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0')
  })

  it('calls onCancel when Cancel is clicked', async () => {
    const onCancel = vi.fn()
    render(<ProgressView progress={progress} phase="Copying" onCancel={onCancel} />)
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onCancel).toHaveBeenCalledOnce()
  })

  it('disables Cancel and shows a cancelling label while canceling', () => {
    render(<ProgressView progress={progress} phase="Copying" canceling onCancel={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Cancelling…' })).toBeDisabled()
  })
})
