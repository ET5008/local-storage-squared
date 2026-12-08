import type { DeviceResponse, DeviceState } from '../api/types'
import { formatBytes, formatCount } from '../format'
import StatusBadge, { type StatusVariant } from './StatusBadge'
import styles from './DeviceCard.module.css'

interface DeviceCardProps {
  /** Latest device snapshot, or null before the first poll/event. */
  device: DeviceResponse | null
}

const STATE_BADGE: Record<DeviceState, StatusVariant> = {
  none: 'idle',
  no_driver: 'error',
  locked: 'warning',
  untrusted: 'warning',
  listing: 'copying',
  ready: 'ready',
  error: 'error',
}

const STATE_BADGE_LABEL: Record<DeviceState, string> = {
  none: 'Not connected',
  no_driver: 'No driver',
  locked: 'Locked',
  untrusted: 'Not trusted',
  listing: 'Reading…',
  ready: 'Ready',
  error: 'Error',
}

/**
 * Shows the connected iPhone's state, message, fix and (when ready) its name,
 * item count and total size. Renders every device state from the contract.
 */
function DeviceCard({ device }: DeviceCardProps) {
  // Before the first device event we show a neutral "connecting" placeholder.
  const state: DeviceState = device?.state ?? 'none'
  const message = device?.message ?? 'Looking for an iPhone…'
  const fix = device?.fix ?? null
  const info = device?.device ?? null

  const name = info?.name ?? null
  const itemCount = info?.item_count ?? null
  const totalBytes = info?.total_bytes ?? null

  return (
    <section className={styles.card} aria-label="Device status">
      <div className={styles.headerRow}>
        <h2 className={styles.name}>{name ?? 'iPhone'}</h2>
        <StatusBadge status={STATE_BADGE[state]} label={STATE_BADGE_LABEL[state]} />
      </div>

      <p className={styles.message}>{message}</p>

      {fix !== null && (
        <p className={styles.fix}>
          <span className={styles.fixLabel}>Fix: </span>
          {fix}
        </p>
      )}

      {state === 'ready' && (
        <dl className={styles.stats}>
          <div className={styles.stat}>
            <dt className={styles.statLabel}>Photos &amp; videos</dt>
            <dd className={styles.statValue}>
              {itemCount !== null ? formatCount(itemCount) : '—'}
            </dd>
          </div>
          <div className={styles.stat}>
            <dt className={styles.statLabel}>Total size</dt>
            <dd className={styles.statValue}>
              {totalBytes !== null ? formatBytes(totalBytes) : '—'}
            </dd>
          </div>
        </dl>
      )}
    </section>
  )
}

export default DeviceCard
