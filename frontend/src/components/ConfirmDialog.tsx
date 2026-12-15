import { useState, type ReactNode } from 'react'
import { Modal } from './Modal'

/**
 * A modal asking to confirm a destructive action. `onConfirm` does the work (and whatever
 * follows on success); if it throws, the message is shown and the dialog stays open.
 * Cancel is focused first so Enter doesn't destroy anything.
 */
export function ConfirmDialog({ label, heading, children, confirmLabel, busyLabel, onConfirm, onClose }: {
  label: string
  heading: ReactNode
  children: ReactNode
  confirmLabel: string
  busyLabel: string
  onConfirm: () => Promise<void>
  onClose: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const confirm = async () => {
    setBusy(true)
    setError(null)
    try {
      await onConfirm()
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }
  return (
    <Modal label={label} onClose={onClose}>
      <h3>{heading}</h3>
      <p className="hint">{children}</p>
      {error && <p role="alert" className="error">{error}</p>}
      <div className="row actions">
        <button type="button" className="danger" disabled={busy} onClick={confirm}>
          {busy ? busyLabel : confirmLabel}
        </button>
        <button type="button" className="ghost" onClick={onClose} autoFocus>Cancel</button>
      </div>
    </Modal>
  )
}
