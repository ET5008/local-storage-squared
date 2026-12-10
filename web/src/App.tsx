import styles from './App.module.css'
import DeviceCard from './components/DeviceCard'
import DrivePicker from './components/DrivePicker'
import PreflightPanel from './components/PreflightPanel'
import BackupButton from './components/BackupButton'
import ProgressView from './components/ProgressView'
import PauseBanner from './components/PauseBanner'
import ReportView from './components/ReportView'
import { useAppController } from './state/useAppController'
import { isDeviceReady } from './state/reducer'

const PHASE_LABEL: Record<string, string> = {
  preparing: 'Preparing',
  copying: 'Copying',
  finishing: 'Finishing up',
  paused: 'Paused',
}

function disabledReason(args: {
  deviceReady: boolean
  hasDrive: boolean
  preflightLoading: boolean
  hasBlockers: boolean
}): string | null {
  if (!args.deviceReady) return 'Connect and unlock the iPhone to begin.'
  if (!args.hasDrive) return 'Select a USB drive to back up to.'
  if (args.preflightLoading) return 'Checking the drive…'
  if (args.hasBlockers) return 'Resolve the blockers above before backing up.'
  return null
}

function App() {
  const ctrl = useAppController()
  const { state } = ctrl
  const backup = state.backup

  const deviceReady = isDeviceReady(state)
  const hasBlockers = (state.preflight?.blockers.length ?? 0) > 0

  const showReport =
    (backup.state === 'done' || backup.state === 'cancelled' || backup.state === 'stopped') &&
    backup.report !== null

  return (
    <main className={styles.app}>
      <header className={styles.header}>
        <h1 className={styles.title}>Local Storage Squared</h1>
        <p className={styles.subtitle}>iPhone photo backup to USB drive</p>
      </header>

      {ctrl.actionError !== null && (
        <p className={styles.error} role="alert">
          {ctrl.actionError}
        </p>
      )}

      {showReport && backup.report !== null ? (
        <ReportView report={backup.report} onDone={ctrl.dismissReport} />
      ) : ctrl.running ? (
        <div className={styles.stack}>
          {backup.state === 'paused' && backup.pause !== null && (
            <PauseBanner pause={backup.pause} />
          )}
          <ProgressView
            progress={backup.progress}
            phase={PHASE_LABEL[backup.state] ?? 'Working'}
            canceling={ctrl.canceling}
            onCancel={ctrl.cancelBackup}
          />
        </div>
      ) : (
        <div className={styles.stack}>
          <DeviceCard device={state.device} />
          <DrivePicker
            drives={ctrl.drives}
            selected={state.selectedDrive}
            loading={ctrl.drivesLoading}
            onSelect={ctrl.selectDrive}
            onRefresh={ctrl.refreshDrives}
          />
          <PreflightPanel preflight={state.preflight} loading={state.preflightLoading} />
          <section className={styles.actionSection} aria-label="Backup actions">
            <BackupButton
              canStart={ctrl.canStart}
              starting={ctrl.starting}
              onStart={ctrl.startBackup}
              disabledReason={disabledReason({
                deviceReady,
                hasDrive: state.selectedDrive !== null,
                preflightLoading: state.preflightLoading,
                hasBlockers,
              })}
            />
          </section>
        </div>
      )}
    </main>
  )
}

export default App
