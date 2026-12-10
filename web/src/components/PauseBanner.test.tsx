import { render, screen } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import PauseBanner from './PauseBanner'

describe('PauseBanner', () => {
  it('renders the exact contract message for a disconnect', () => {
    render(
      <PauseBanner
        pause={{ reason: 'phone_disconnected', message: 'Reconnect and unlock the iPhone.' }}
      />,
    )
    expect(screen.getByText('Reconnect and unlock the iPhone.')).toBeInTheDocument()
    expect(screen.getByText('Backup paused')).toBeInTheDocument()
  })

  it('renders the exact contract message for a lock', () => {
    render(
      <PauseBanner
        pause={{ reason: 'phone_locked', message: 'Reconnect and unlock the iPhone.' }}
      />,
    )
    expect(screen.getByText('Reconnect and unlock the iPhone.')).toBeInTheDocument()
  })

  it('uses role=alert so it is announced', () => {
    render(
      <PauseBanner
        pause={{ reason: 'phone_locked', message: 'Reconnect and unlock the iPhone.' }}
      />,
    )
    expect(screen.getByRole('alert')).toBeInTheDocument()
  })
})
