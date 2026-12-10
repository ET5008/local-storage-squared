import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, it, expect, vi } from 'vitest'
import BackupButton from './BackupButton'

describe('BackupButton', () => {
  it('is enabled and clickable when canStart is true', async () => {
    const onStart = vi.fn()
    render(<BackupButton canStart onStart={onStart} />)
    const btn = screen.getByRole('button', { name: 'Start backup' })
    expect(btn).toBeEnabled()
    await userEvent.click(btn)
    expect(onStart).toHaveBeenCalledOnce()
  })

  it('is disabled when canStart is false', () => {
    render(<BackupButton canStart={false} onStart={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Start backup' })).toBeDisabled()
  })

  it('shows the disabled reason when disabled', () => {
    render(
      <BackupButton
        canStart={false}
        onStart={vi.fn()}
        disabledReason="Select a usable drive first."
      />,
    )
    expect(screen.getByText('Select a usable drive first.')).toBeInTheDocument()
  })

  it('shows a starting label and disables while starting', () => {
    render(<BackupButton canStart starting onStart={vi.fn()} />)
    const btn = screen.getByRole('button', { name: 'Start backup' })
    expect(btn).toBeDisabled()
    expect(btn).toHaveTextContent('Starting…')
  })
})
