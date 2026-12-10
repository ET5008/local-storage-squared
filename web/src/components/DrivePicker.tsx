import type { DriveInfo } from '../api/types'
import { formatBytes } from '../format'
import styles from './DrivePicker.module.css'

interface DrivePickerProps {
  drives: DriveInfo[]
  /** Root of the currently selected drive, or null. */
  selected: string | null
  /** True while the drive list is being (re)loaded. */
  loading?: boolean
  /** Disable selection (e.g. while a backup is running). */
  disabled?: boolean
  onSelect: (root: string) => void
  onRefresh: () => void
}

/**
 * Lists USB drives with filesystem, free space, a "known" badge and an
 * unusable reason. Lets the user pick one and refresh the list.
 */
function DrivePicker({
  drives,
  selected,
  loading = false,
  disabled = false,
  onSelect,
  onRefresh,
}: DrivePickerProps) {
  return (
    <section className={styles.panel} aria-label="Backup drive">
      <div className={styles.headerRow}>
        <h2 className={styles.heading}>Backup drive</h2>
        <button
          type="button"
          className={styles.refresh}
          onClick={onRefresh}
          disabled={loading}
        >
          {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      {drives.length === 0 ? (
        <p className={styles.empty}>
          No USB drive found. Plug in a drive and press Refresh.
        </p>
      ) : (
        <ul className={styles.list} role="radiogroup" aria-label="Available drives">
          {drives.map((drive) => {
            const isSelected = drive.root === selected
            const selectable = drive.usable && !disabled
            return (
              <li key={drive.root}>
                <button
                  type="button"
                  role="radio"
                  aria-checked={isSelected}
                  className={`${styles.drive} ${isSelected ? styles.driveSelected : ''}`}
                  disabled={!selectable}
                  onClick={() => onSelect(drive.root)}
                >
                  <span className={styles.driveMain}>
                    <span className={styles.driveName}>
                      {drive.root} {drive.label && <span className={styles.driveLabel}>({drive.label})</span>}
                    </span>
                    {drive.known && (
                      <span className={styles.knownBadge}>Known</span>
                    )}
                  </span>
                  <span className={styles.driveMeta}>
                    {drive.filesystem} · {formatBytes(drive.free_bytes)} free of{' '}
                    {formatBytes(drive.total_bytes)}
                  </span>
                  {!drive.usable && drive.reason !== null && (
                    <span className={styles.unusable}>{drive.reason}</span>
                  )}
                </button>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

export default DrivePicker
