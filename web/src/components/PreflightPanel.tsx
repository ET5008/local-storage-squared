import type { PreflightResponse } from '../api/types'
import { formatBytes, formatCount } from '../format'
import styles from './PreflightPanel.module.css'

interface PreflightPanelProps {
  preflight: PreflightResponse | null
  loading?: boolean
}

/**
 * Shows the pre-flight summary: bytes and counts to copy/skip, any blockers
 * (which disable Back up), and any warnings. Blockers are rendered with their
 * contract codes and messages.
 */
function PreflightPanel({ preflight, loading = false }: PreflightPanelProps) {
  if (loading) {
    return (
      <section className={styles.panel} aria-label="Pre-flight check">
        <p className={styles.checking} role="status">
          Checking the drive…
        </p>
      </section>
    )
  }

  if (!preflight) {
    return (
      <section className={styles.panel} aria-label="Pre-flight check">
        <p className={styles.empty}>Select a drive to check what will be backed up.</p>
      </section>
    )
  }

  const { blockers, warnings } = preflight
  const skippedExts = Object.entries(preflight.skipped_extensions)

  return (
    <section className={styles.panel} aria-label="Pre-flight check">
      <h2 className={styles.heading}>Ready to back up</h2>

      <dl className={styles.stats}>
        <div className={styles.stat}>
          <dt className={styles.statLabel}>To copy</dt>
          <dd className={styles.statValue}>
            {formatCount(preflight.to_copy_count)} files · {formatBytes(preflight.to_copy_bytes)}
          </dd>
        </div>
        <div className={styles.stat}>
          <dt className={styles.statLabel}>Already backed up</dt>
          <dd className={styles.statValue}>{formatCount(preflight.skip_count)} files</dd>
        </div>
        {preflight.recopy_count > 0 && (
          <div className={styles.stat}>
            <dt className={styles.statLabel}>Re-copy (missing)</dt>
            <dd className={styles.statValue}>{formatCount(preflight.recopy_count)} files</dd>
          </div>
        )}
        <div className={styles.stat}>
          <dt className={styles.statLabel}>Drive free</dt>
          <dd className={styles.statValue}>
            {formatBytes(preflight.free_bytes)} (needs {formatBytes(preflight.required_bytes)})
          </dd>
        </div>
      </dl>

      {blockers.length > 0 && (
        <ul className={styles.blockers} aria-label="Blockers">
          {blockers.map((b) => (
            <li key={b.code} className={styles.blocker} data-code={b.code}>
              <span className={styles.blockerIcon} aria-hidden="true">
                ⛔
              </span>
              {b.message}
            </li>
          ))}
        </ul>
      )}

      {warnings.length > 0 && (
        <ul className={styles.warnings} aria-label="Warnings">
          {warnings.map((w) => (
            <li key={w.code} className={styles.warning} data-code={w.code}>
              <span className={styles.warningIcon} aria-hidden="true">
                ⚠
              </span>
              {w.message}
            </li>
          ))}
        </ul>
      )}

      {skippedExts.length > 0 && (
        <p className={styles.skipped}>
          Skipped file types:{' '}
          {skippedExts.map(([ext, count], i) => (
            <span key={ext}>
              {i > 0 && ', '}
              {ext} ({formatCount(count)})
            </span>
          ))}
        </p>
      )}
    </section>
  )
}

export default PreflightPanel
