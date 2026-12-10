import styles from './StatusBadge.module.css'

export type StatusVariant = 'idle' | 'ready' | 'copying' | 'paused' | 'done' | 'error' | 'warning'

interface StatusBadgeProps {
  status: StatusVariant
  label: string
}

/**
 * Displays a small coloured badge with a status label.
 * All colour combinations meet WCAG AA contrast on white backgrounds.
 */
function StatusBadge({ status, label }: StatusBadgeProps) {
  return (
    <span
      className={`${styles.badge} ${styles[status]}`}
      role="status"
      aria-label={label}
    >
      {label}
    </span>
  )
}

export default StatusBadge
