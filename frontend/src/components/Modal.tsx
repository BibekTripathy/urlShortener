import { useEffect, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

export function Modal({ label, onClose, children }: { label: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])
  // Portaled to <body> so it centers in the viewport and doesn't inherit table-cell styles.
  return createPortal(
    <div className="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div role="dialog" aria-modal="true" aria-label={label} className="modal card">
        {children}
      </div>
    </div>,
    document.body,
  )
}
