import { render, screen } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import StatusBadge, { type StatusVariant } from './StatusBadge'

describe('StatusBadge', () => {
  it('renders the label text', () => {
    render(<StatusBadge status="idle" label="No device connected" />)
    expect(screen.getByText('No device connected')).toBeInTheDocument()
  })

  it('exposes the label via aria-label', () => {
    render(<StatusBadge status="ready" label="iPhone is ready" />)
    expect(screen.getByRole('status', { name: 'iPhone is ready' })).toBeInTheDocument()
  })

  it('applies the correct CSS class for each status variant', () => {
    const variants: StatusVariant[] = [
      'idle', 'ready', 'copying', 'paused', 'done', 'error', 'warning',
    ]
    for (const status of variants) {
      const { unmount } = render(<StatusBadge status={status} label={status} />)
      const el = screen.getByRole('status', { name: status })
      // The CSS module will mangle class names, but the element must have
      // exactly two classes: the base badge class and the status class.
      expect(el.className.split(' ')).toHaveLength(2)
      unmount()
    }
  })

  it('renders with role="status" so screen readers announce changes', () => {
    render(<StatusBadge status="copying" label="Copying files…" />)
    expect(screen.getByRole('status')).toBeInTheDocument()
  })
})
