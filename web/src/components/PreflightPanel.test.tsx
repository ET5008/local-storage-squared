import { render, screen } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import PreflightPanel from './PreflightPanel'
import type { PreflightResponse } from '../api/types'

const base: PreflightResponse = {
  drive: 'E:\\',
  device_id: '00008110-fake',
  to_copy_count: 412,
  to_copy_bytes: 1_830_000_000,
  skip_count: 9856,
  recopy_count: 0,
  free_bytes: 400_000_000_000,
  required_bytes: 1_921_500_000,
  blockers: [],
  warnings: [],
  skipped_extensions: { '.aae': 20 },
}

describe('PreflightPanel', () => {
  it('shows a prompt when there is no preflight', () => {
    render(<PreflightPanel preflight={null} />)
    expect(screen.getByText(/Select a drive/)).toBeInTheDocument()
  })

  it('shows a checking message while loading', () => {
    render(<PreflightPanel preflight={null} loading />)
    expect(screen.getByText('Checking the drive…')).toBeInTheDocument()
  })

  it('renders counts and bytes', () => {
    render(<PreflightPanel preflight={base} />)
    expect(screen.getByText(/412 files/)).toBeInTheDocument()
    expect(screen.getByText(/1\.8 GB/)).toBeInTheDocument()
    expect(screen.getByText(/9,856 files/)).toBeInTheDocument()
  })

  it('renders skipped extensions', () => {
    render(<PreflightPanel preflight={base} />)
    expect(screen.getByText(/\.aae \(20\)/)).toBeInTheDocument()
  })

  it('renders a blocker when present', () => {
    render(
      <PreflightPanel
        preflight={{
          ...base,
          blockers: [{ code: 'low_space', message: 'Needs 1.9 GB, the drive has 1.2 GB free.' }],
        }}
      />,
    )
    expect(screen.getByText('Needs 1.9 GB, the drive has 1.2 GB free.')).toBeInTheDocument()
    expect(screen.getByLabelText('Blockers')).toBeInTheDocument()
  })

  it('renders a warning when present', () => {
    render(
      <PreflightPanel
        preflight={{
          ...base,
          warnings: [
            { code: 'placeholders', message: '3 files are empty on the phone and may only be in iCloud.', count: 3 },
          ],
        }}
      />,
    )
    expect(
      screen.getByText('3 files are empty on the phone and may only be in iCloud.'),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Warnings')).toBeInTheDocument()
  })

  it('renders a recopy count when non-zero', () => {
    render(<PreflightPanel preflight={{ ...base, recopy_count: 7 }} />)
    expect(screen.getByText('Re-copy (missing)')).toBeInTheDocument()
    expect(screen.getByText('7 files')).toBeInTheDocument()
  })
})
