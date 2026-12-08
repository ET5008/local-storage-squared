import type { BackupProgress } from '../api/types'
import { formatBytes, formatCount, formatEta, formatSpeed } from '../format'
import styles from './ProgressView.module.css'

interface ProgressViewProps {
  progress: BackupProgress | null
  /** Shown in the heading, e.g. "Copying" or "Preparing". */
  phase: string
  canceling?: boolean
  onCancel: () => void
}

/**
 * The live progress view: a bar, file and byte counts, speed, ETA, the current
 * file(s) and a Cancel button.
 */
function ProgressView({ progress, phase, canceling = false, onCancel }: ProgressViewProps) {
  const pct =
    progress && progress.total_bytes > 0
      ? Math.min(100, Math.round((progress.done_bytes / progress.total_bytes) * 100))
      : 0

  const current = progress?.current_files ?? []

  return (
    <section className={styles.panel} aria-label="Backup progress">
      <div className={styles.headerRow}>
        <h2 className={styles.heading}>{phase}</h2>
        <button
          type="button"
          className={styles.cancel}
          onClick={onCancel}
          disabled={canceling}
        >
          {canceling ? 'Cancelling…' : 'Cancel'}
        </button>
      </div>

      <div
        className={styles.barTrack}
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-label="Backup progress"
      >
        <div className={styles.barFill} style={{ width: `${pct}%` }} />
      </div>

      {progress ? (
        <>
          <p className={styles.counts}>
            {formatCount(progress.done_files)} of {formatCount(progress.total_files)} files
            {progress.failed_files > 0 && (
              <span className={styles.failed}>
                {' '}
                · {formatCount(progress.failed_files)} failed
              </span>
            )}
            {' · '}
            {formatBytes(progress.done_bytes)} of {formatBytes(progress.total_bytes)}
          </p>
          <p className={styles.rate}>
            {formatSpeed(progress.bytes_per_sec)} · about {formatEta(progress.eta_seconds)} left
          </p>
          {current.length > 0 && (
            <p className={styles.current} title={current.join(', ')}>
              {current.length === 1
                ? current[0]
                : `${current[0]} (+${current.length - 1} more)`}
            </p>
          )}
        </>
      ) : (
        <p className={styles.counts}>Starting…</p>
      )}
    </section>
  )
}

export default ProgressView
