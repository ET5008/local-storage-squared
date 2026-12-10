/**
 * Small formatting helpers for human-readable bytes, durations and speeds.
 * Deterministic and locale-independent so tests can assert exact strings.
 */

/** Format an integer byte count as a human-readable string (e.g. "1.8 GB"). */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1000) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB', 'PB']
  let value = bytes / 1000
  let unitIndex = 0
  while (value >= 1000 && unitIndex < units.length - 1) {
    value /= 1000
    unitIndex += 1
  }
  // One decimal place, but drop a trailing ".0".
  const rounded = Math.round(value * 10) / 10
  const text = Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1)
  return `${text} ${units[unitIndex]}`
}

/** Format a per-second byte rate as e.g. "36.0 MB/s". */
export function formatSpeed(bytesPerSec: number): string {
  return `${formatBytes(bytesPerSec)}/s`
}

/** Format a whole-number count with thousands separators (e.g. "10,268"). */
export function formatCount(n: number): string {
  return n.toLocaleString('en-US')
}

/** Format a duration in seconds as e.g. "36s", "1m 05s" or "1h 02m 05s". */
export function formatDuration(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) return '0s'
  const secs = Math.round(totalSeconds)
  const h = Math.floor(secs / 3600)
  const m = Math.floor((secs % 3600) / 60)
  const s = secs % 60
  if (h > 0) {
    return `${h}h ${String(m).padStart(2, '0')}m ${String(s).padStart(2, '0')}s`
  }
  if (m > 0) {
    return `${m}m ${String(s).padStart(2, '0')}s`
  }
  return `${s}s`
}

/** Format an ETA in seconds as a short "about …" phrase. */
export function formatEta(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return 'less than a minute'
  return formatDuration(seconds)
}
