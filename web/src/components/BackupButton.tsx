import styles from './BackupButton.module.css'

interface BackupButtonProps {
  /** Whether a backup can be started right now. */
  canStart: boolean
  /** True while the start request is in flight. */
  starting?: boolean
  onStart: () => void
  /** Optional hint explaining why the button is disabled. */
  disabledReason?: string | null
}

/**
 * The large, primary "Back up" action. Disabled unless a backup can start.
 */
function BackupButton({
  canStart,
  starting = false,
  onStart,
  disabledReason = null,
}: BackupButtonProps) {
  const disabled = !canStart || starting
  return (
    <div className={styles.wrap}>
      <button
        type="button"
        className={styles.button}
        onClick={onStart}
        disabled={disabled}
        aria-label="Start backup"
      >
        {starting ? 'Starting…' : 'Back up'}
      </button>
      {disabled && disabledReason !== null && (
        <p className={styles.reason}>{disabledReason}</p>
      )}
    </div>
  )
}

export default BackupButton
