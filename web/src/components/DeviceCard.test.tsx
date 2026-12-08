import { render, screen } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import DeviceCard from './DeviceCard'
import type { DeviceResponse } from '../api/types'

const ready: DeviceResponse = {
  state: 'ready',
  message: 'iPhone is ready.',
  fix: null,
  device: {
    id: '00008110-fake',
    name: "Alex's iPhone",
    source: 'afc',
    item_count: 10268,
    total_bytes: 34_228_935_497,
  },
}

describe('DeviceCard', () => {
  it('renders the ready state with name, count and size', () => {
    render(<DeviceCard device={ready} />)
    expect(screen.getByText("Alex's iPhone")).toBeInTheDocument()
    expect(screen.getByText('iPhone is ready.')).toBeInTheDocument()
    expect(screen.getByText('Ready')).toBeInTheDocument()
    expect(screen.getByText('10,268')).toBeInTheDocument()
    expect(screen.getByText('34.2 GB')).toBeInTheDocument()
  })

  it('renders none with its message and fix', () => {
    render(
      <DeviceCard
        device={{
          state: 'none',
          message: 'No iPhone connected.',
          fix: 'Plug in the iPhone with a data cable.',
          device: null,
        }}
      />,
    )
    expect(screen.getByText('No iPhone connected.')).toBeInTheDocument()
    expect(screen.getByText('Plug in the iPhone with a data cable.')).toBeInTheDocument()
    expect(screen.getByText('Not connected')).toBeInTheDocument()
  })

  it('renders no_driver with its fix', () => {
    render(
      <DeviceCard
        device={{
          state: 'no_driver',
          message: "Apple's device drivers are missing.",
          fix: 'Install Apple Devices from the Microsoft Store, then reconnect.',
          device: null,
        }}
      />,
    )
    expect(screen.getByText("Apple's device drivers are missing.")).toBeInTheDocument()
    expect(
      screen.getByText('Install Apple Devices from the Microsoft Store, then reconnect.'),
    ).toBeInTheDocument()
    expect(screen.getByText('No driver')).toBeInTheDocument()
  })

  it('renders locked with its fix and no stats', () => {
    render(
      <DeviceCard
        device={{
          state: 'locked',
          message: 'iPhone is locked.',
          fix: 'Unlock the iPhone.',
          device: { id: null, name: null, source: 'afc', item_count: null, total_bytes: null },
        }}
      />,
    )
    expect(screen.getByText('iPhone is locked.')).toBeInTheDocument()
    expect(screen.getByText('Unlock the iPhone.')).toBeInTheDocument()
    expect(screen.getByText('Locked')).toBeInTheDocument()
    expect(screen.queryByText('Photos & videos')).not.toBeInTheDocument()
  })

  it('renders untrusted with its fix', () => {
    render(
      <DeviceCard
        device={{
          state: 'untrusted',
          message: "This PC isn't trusted yet.",
          fix: 'Unlock the iPhone and tap Trust.',
          device: { id: null, name: null, source: 'afc', item_count: null, total_bytes: null },
        }}
      />,
    )
    expect(screen.getByText("This PC isn't trusted yet.")).toBeInTheDocument()
    expect(screen.getByText('Unlock the iPhone and tap Trust.')).toBeInTheDocument()
    expect(screen.getByText('Not trusted')).toBeInTheDocument()
  })

  it('renders listing', () => {
    render(
      <DeviceCard
        device={{
          state: 'listing',
          message: 'Reading the photo library…',
          fix: null,
          device: { id: '00008110-fake', name: "Alex's iPhone", source: 'afc', item_count: null, total_bytes: null },
        }}
      />,
    )
    expect(screen.getByText('Reading the photo library…')).toBeInTheDocument()
    expect(screen.getByText('Reading…')).toBeInTheDocument()
  })

  it('renders error', () => {
    render(
      <DeviceCard
        device={{ state: 'error', message: 'An unexpected error occurred.', fix: null, device: null }}
      />,
    )
    expect(screen.getByText('An unexpected error occurred.')).toBeInTheDocument()
    expect(screen.getByText('Error')).toBeInTheDocument()
  })

  it('renders a placeholder when device is null', () => {
    render(<DeviceCard device={null} />)
    expect(screen.getByText('Looking for an iPhone…')).toBeInTheDocument()
    expect(screen.getByText('Not connected')).toBeInTheDocument()
  })
})
