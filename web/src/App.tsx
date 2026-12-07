import styles from './App.module.css'
import StatusBadge from './components/StatusBadge'

function App() {
  return (
    <main className={styles.app}>
      <header className={styles.header}>
        <h1 className={styles.title}>Local Storage Squared</h1>
        <p className={styles.subtitle}>iPhone photo backup to USB drive</p>
      </header>

      <section className={styles.deviceSection} aria-label="Device status">
        <StatusBadge status="idle" label="No device connected" />
      </section>

      <section className={styles.actionSection} aria-label="Backup actions">
        <button
          type="button"
          className={styles.backupButton}
          aria-label="Start backup"
          disabled
        >
          Back up
        </button>
      </section>
    </main>
  )
}

export default App
