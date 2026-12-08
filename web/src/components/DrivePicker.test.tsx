import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, it, expect, vi } from 'vitest'
import DrivePicker from './DrivePicker'
import type { DriveInfo } from '../api/types'

const usableDrive: DriveInfo = {
  root: 'E:\\',
  label: 'BACKUP',
  filesystem: 'exFAT',
  free_bytes: 400_000_000_000,
  total_bytes: 500_000_000_000,
  known: true,
  last_backup_at: '2026-12-01T20:15:00Z',
  usable: true,
  reason: null,
}

const fat32Drive: DriveInfo = {
  root: 'G:\\',
  label: 'OLD',
  filesystem: 'FAT32',
  free_bytes: 10_000_000_000,
  total_bytes: 32_000_000_000,
  known: false,
  last_backup_at: null,
  usable: false,
  reason: 'FAT32 does not support files over 4 GB.',
}

describe('DrivePicker', () => {
  it('renders an empty message when there are no drives', () => {
    render(
      <DrivePicker drives={[]} selected={null} onSelect={vi.fn()} onRefresh={vi.fn()} />,
    )
    expect(screen.getByText(/No USB drive found/)).toBeInTheDocument()
  })

  it('renders a usable drive with filesystem, free space and known badge', () => {
    render(
      <DrivePicker drives={[usableDrive]} selected={null} onSelect={vi.fn()} onRefresh={vi.fn()} />,
    )
    expect(screen.getByText(/E:\\/)).toBeInTheDocument()
    expect(screen.getByText('(BACKUP)')).toBeInTheDocument()
    expect(screen.getByText('Known')).toBeInTheDocument()
    expect(screen.getByText(/exFAT/)).toBeInTheDocument()
    expect(screen.getByText(/400 GB free/)).toBeInTheDocument()
  })

  it('renders an unusable drive with its reason and disables it', () => {
    render(
      <DrivePicker drives={[fat32Drive]} selected={null} onSelect={vi.fn()} onRefresh={vi.fn()} />,
    )
    expect(screen.getByText('FAT32 does not support files over 4 GB.')).toBeInTheDocument()
    const radio = screen.getByRole('radio')
    expect(radio).toBeDisabled()
  })

  it('marks the selected drive as checked', () => {
    render(
      <DrivePicker drives={[usableDrive]} selected={usableDrive.root} onSelect={vi.fn()} onRefresh={vi.fn()} />,
    )
    expect(screen.getByRole('radio')).toHaveAttribute('aria-checked', 'true')
  })

  it('calls onSelect when a usable drive is clicked', async () => {
    const onSelect = vi.fn()
    render(
      <DrivePicker drives={[usableDrive]} selected={null} onSelect={onSelect} onRefresh={vi.fn()} />,
    )
    await userEvent.click(screen.getByRole('radio'))
    expect(onSelect).toHaveBeenCalledWith('E:\\')
  })

  it('calls onRefresh when Refresh is clicked', async () => {
    const onRefresh = vi.fn()
    render(
      <DrivePicker drives={[usableDrive]} selected={null} onSelect={vi.fn()} onRefresh={onRefresh} />,
    )
    await userEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(onRefresh).toHaveBeenCalledOnce()
  })

  it('shows a loading label and disables Refresh while loading', () => {
    render(
      <DrivePicker drives={[]} selected={null} loading onSelect={vi.fn()} onRefresh={vi.fn()} />,
    )
    expect(screen.getByRole('button', { name: 'Refreshing…' })).toBeDisabled()
  })

  it('disables selection when disabled is set', () => {
    render(
      <DrivePicker
        drives={[usableDrive]}
        selected={null}
        disabled
        onSelect={vi.fn()}
        onRefresh={vi.fn()}
      />,
    )
    expect(screen.getByRole('radio')).toBeDisabled()
  })
})
