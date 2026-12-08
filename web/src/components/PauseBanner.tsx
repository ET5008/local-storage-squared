import type { PauseInfo } from '../api/types'
import styles from './PauseBanner.module.css'

interface PauseBannerProps {
  pause: PauseInfo
}

/**
 * Shown while a backup is paused. Displays the pause message from the server
 * (per the contract, "Reconnect and unlock the iPhone."). The run resumes on
 * its own when the phone is back.
 */
function PauseBanner({ pause }: PauseBannerProps) {
  return (
    <div className={styles.banner} role="alert">
      <span className={styles.icon} aria-hidden="true">
        ⏸
      </span>
      <div>
        <p className={styles.title}>Backup paused</p>
        <p className={styles.message}>{pause.message}</p>
      </div>
    </div>
  )
}

export default PauseBanner
