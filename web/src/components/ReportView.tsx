import type { ReportObject } from '../api/types'
import { formatBytes, formatCount, formatDuration } from '../format'
import StatusBadge, { type StatusVariant } from './StatusBadge'
import styles from './ReportView.module.css'

interface ReportViewProps {
  report: ReportObject
  onDone?: () => void
}

const OUTCOME_BADGE: Record<ReportObject['outcome'], StatusVariant> = {
  completed: 'done',
  cancelled: 'warning',
  stopped: 'error',
}

const OUTCOME_LABEL: Record<ReportObject['outcome'], string> = {
  completed: 'Completed',
  cancelled: 'Cancelled',
  stopped: 'Stopped',
}

const STOP_REASON_TEXT: Record<'drive_removed' | 'drive_full', string> = {
  drive_removed: 'The drive was removed.',
  drive_full: 'The drive is full.',
}

/**
 * Shows a finished run's report: outcome, all counts and bytes, duration, the
 * failed-files list, the log path, and (when stopped) the stop reason with the
 * remaining count and bytes.
 */
function ReportView({ report, onDone }: ReportViewProps) {
  return (
    <section className={styles.panel} aria-label="Backup report">
      <div className={styles.headerRow}>
        <h2 className={styles.heading}>Backup report</h2>
        <StatusBadge
          status={OUTCOME_BADGE[report.outcome]}
          label={OUTCOME_LABEL[report.outcome]}
        />
      </div>

      {report.stop_reason !== null && (
        <p className={styles.stopReason} role="alert">
          {STOP_REASON_TEXT[report.stop_reason]} {formatCount(report.remaining_count)} files (
          {formatBytes(report.remaining_bytes)}) were not copied.
        </p>
      )}

      <dl className={styles.stats}>
        <div className={styles.stat}>
          <dt className={styles.statLabel}>Copied</dt>
          <dd className={styles.statValue}>{formatCount(report.copied)}</dd>
        </div>
        <div className={styles.stat}>
          <dt className={styles.statLabel}>Skipped</dt>
          <dd className={styles.statValue}>{formatCount(report.skipped)}</dd>
        </div>
        <div className={styles.stat}>
          <dt className={styles.statLabel}>Duplicates</dt>
          <dd className={styles.statValue}>{formatCount(report.duplicates)}</dd>
        </div>
        <div className={styles.stat}>
          <dt className={styles.statLabel}>Failed</dt>
          <dd className={`${styles.statValue} ${report.failed > 0 ? styles.failedValue : ''}`}>
            {formatCount(report.failed)}
          </dd>
        </div>
        <div className={styles.stat}>
          <dt className={styles.statLabel}>Copied size</dt>
          <dd className={styles.statValue}>{formatBytes(report.bytes)}</dd>
        </div>
        <div className={styles.stat}>
          <dt className={styles.statLabel}>Duration</dt>
          <dd className={styles.statValue}>{formatDuration(report.duration_seconds)}</dd>
        </div>
      </dl>

      {report.warnings.length > 0 && (
        <ul className={styles.warnings} aria-label="Warnings">
          {report.warnings.map((w) => (
            <li key={w.code} className={styles.warning}>
              {w.message}
            </li>
          ))}
        </ul>
      )}

      {report.failed_files.length > 0 && (
        <details className={styles.failedFiles}>
          <summary className={styles.failedSummary}>
            {formatCount(report.failed_files.length)} failed{' '}
            {report.failed_files.length === 1 ? 'file' : 'files'}
          </summary>
          <ul className={styles.failedList}>
            {report.failed_files.map((f) => (
              <li key={f.path} className={styles.failedItem}>
                <span className={styles.failedPath}>{f.path}</span>
                <span className={styles.failedReason}>{f.reason}</span>
              </li>
            ))}
          </ul>
        </details>
      )}

      <dl className={styles.meta}>
        <div className={styles.metaRow}>
          <dt className={styles.metaLabel}>Source</dt>
          <dd className={styles.metaValue}>{report.source}</dd>
        </div>
        <div className={styles.metaRow}>
          <dt className={styles.metaLabel}>Log file</dt>
          <dd className={styles.metaValue}>
            <code className={styles.logPath}>{report.log_path}</code>
          </dd>
        </div>
      </dl>

      {onDone && (
        <div className={styles.actions}>
          <button type="button" className={styles.doneButton} onClick={onDone}>
            Done
          </button>
        </div>
      )}
    </section>
  )
}

export default ReportView
