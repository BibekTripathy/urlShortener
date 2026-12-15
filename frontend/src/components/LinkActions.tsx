import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { deleteLink, updateLink, type Link, type UpdateLinkInput } from '../api'
import { shortHost } from '../links'

/** ISO timestamp -> value for <input type="datetime-local"> (local time, minute precision). */
function toLocalInput(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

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

// Same limits as the API (backend/app/schemas.py) and the create form, for instant feedback.
const PW_MIN = 4
const PW_MAX = 128
const MAX_CLICKS = 1_000_000

/** null if the password is acceptable. Code points, like the server's len(): an emoji is one. */
function passwordProblem(password: string): string | null {
  const n = Array.from(password).length
  return n < PW_MIN || n > PW_MAX ? `Password must be ${PW_MIN}–${PW_MAX} characters.` : null
}

/** What the password control does on Save. Links that have one can keep, change or drop it. */
type PasswordMode = 'keep' | 'change' | 'remove'

function EditDialog({ link, onClose, onSaved }: {
  link: Link; onClose: () => void; onSaved: (l: Link) => void
}) {
  const initialExpiry = toLocalInput(link.expires_at)
  const [url, setUrl] = useState(link.url)
  const [never, setNever] = useState(link.expires_at === null)
  const [expiry, setExpiry] = useState(initialExpiry)
  const [maxClicks, setMaxClicks] = useState(link.max_clicks === null ? '' : String(link.max_clicks))
  // Without a password the mode is implicitly "set if typed" (an empty field = none).
  const [pwMode, setPwMode] = useState<PasswordMode>('keep')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const urlRef = useRef<HTMLInputElement>(null)
  useEffect(() => { urlRef.current?.focus() }, [])

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    // Only changed fields are sent: PATCH leaves everything omitted as it is.
    const changes: UpdateLinkInput = {}
    if (url.trim() !== link.url) {
      if (!/^https?:\/\/\S+$/i.test(url.trim())) {
        setError('Enter an absolute http(s) URL.')
        return
      }
      changes.url = url.trim()
    }

    // Max clicks: empty = unlimited, sent as an explicit null, but only if there was a limit.
    const rawMax = maxClicks.trim()
    if (rawMax && (!/^\d+$/.test(rawMax) || Number(rawMax) < 1 || Number(rawMax) > MAX_CLICKS)) {
      setError(`Max clicks must be a whole number from 1 to ${MAX_CLICKS.toLocaleString('en-US')}, or empty for unlimited.`)
      return
    }
    const newMax = rawMax ? Number(rawMax) : null
    if (newMax !== link.max_clicks) changes.max_clicks = newMax

    // Password: the current one is never shown (the API only says has_password), so the
    // only choices are to set a new one or (if there is one) to remove it.
    const settingPassword = link.has_password ? pwMode === 'change' : password !== ''
    if (settingPassword) {
      const problem = passwordProblem(password)
      if (problem) {
        setError(problem)
        return
      }
      changes.password = password
    } else if (link.has_password && pwMode === 'remove') {
      changes.password = null
    }
    if (never) {
      if (link.expires_at !== null) changes.expires_at = null
    } else if (expiry !== initialExpiry || link.expires_at === null) {
      const d = new Date(expiry)
      if (!expiry || Number.isNaN(d.getTime())) {
        setError('Pick an expiry date or choose “never expires”.')
        return
      }
      if (d.getTime() <= Date.now()) {
        setError('The expiry must be in the future.')
        return
      }
      changes.expires_at = d.toISOString()
    }
    if (Object.keys(changes).length === 0) {
      onClose()
      return
    }
    setBusy(true)
    setError(null)
    try {
      onSaved(await updateLink(link.code, changes, link.domain_id))
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }

  return (
    <Modal label={`Edit ${link.code}`} onClose={onClose}>
      <form className="stack" onSubmit={submit} noValidate>
        <h3>Edit {shortHost(link.short_url)}</h3>
        <label>
          Destination URL
          <input ref={urlRef} type="url" value={url} onChange={(e) => setUrl(e.target.value)} required />
        </label>
        <label className="inline">
          <input type="checkbox" checked={never} onChange={(e) => setNever(e.target.checked)} />
          Never expires
        </label>
        {!never && (
          <label>
            Expires at
            <input type="datetime-local" value={expiry} onChange={(e) => setExpiry(e.target.value)} />
          </label>
        )}
        <label>
          Max clicks
          {/* Text + numeric keyboard, not type="number" (which reports junk as ""). */}
          <input inputMode="numeric" value={maxClicks} placeholder="unlimited"
            onChange={(e) => setMaxClicks(e.target.value)} />
        </label>
        {link.uses > 0 && (
          // Spent uses are never reset, so a limit at or below this disables the link.
          <p className="hint">Used {link.uses.toLocaleString()} {link.uses === 1 ? 'time' : 'times'} so
            far. A limit at or below that stops the link (410 Gone).</p>
        )}
        {link.has_password ? (
          <>
            <label>
              Password
              <select value={pwMode} onChange={(e) => setPwMode(e.target.value as PasswordMode)}>
                <option value="keep">Keep current password</option>
                <option value="change">Change password</option>
                <option value="remove">Remove password</option>
              </select>
            </label>
            {pwMode === 'change' && (
              <label>
                New password
                <input type="password" autoComplete="new-password" value={password}
                  onChange={(e) => setPassword(e.target.value)} />
              </label>
            )}
          </>
        ) : (
          <label>
            Set password
            {/* new-password: the browser must not fill in the account password here. */}
            <input type="password" autoComplete="new-password" value={password} placeholder="none"
              onChange={(e) => setPassword(e.target.value)} />
          </label>
        )}
        <p className="hint">The short code can't be changed.</p>
        {error && <p role="alert" className="error">{error}</p>}
        <div className="row actions">
          <button type="submit" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Modal>
  )
}

function DeleteDialog({ link, onClose, onDeleted }: {
  link: Link; onClose: () => void; onDeleted: (code: string) => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const short = shortHost(link.short_url)
  const confirm = async () => {
    setBusy(true)
    setError(null)
    try {
      await deleteLink(link.code, link.domain_id)
      onDeleted(link.code)
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }
  return (
    <Modal label={`Delete ${link.code}`} onClose={onClose}>
      <h3>Delete {short}?</h3>
      <p className="hint">
        The short link stops working (visitors get “410 Gone”) and its stats are hidden.
        The code stays reserved and can't be reused.
      </p>
      {error && <p role="alert" className="error">{error}</p>}
      <div className="row actions">
        <button type="button" className="danger" disabled={busy} onClick={confirm}>
          {busy ? 'Deleting…' : 'Delete'}
        </button>
        <button type="button" className="ghost" onClick={onClose} autoFocus>Cancel</button>
      </div>
    </Modal>
  )
}

/** "⋯" button with a small menu: QR code (optional), Edit, Delete. */
function ActionsMenu({ code, onQr, onEdit, onDelete }: {
  code: string; onQr?: () => void; onEdit: () => void; onDelete: () => void
}) {
  const [open, setOpen] = useState(false)
  const wrap = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const menuId = useId()

  useEffect(() => {
    if (!open) return
    wrap.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { setOpen(false); trigger.current?.focus() }
    }
    const onDown = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('keydown', onKey)
    document.addEventListener('mousedown', onDown)
    return () => {
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('mousedown', onDown)
    }
  }, [open])

  const onMenuKey = (e: React.KeyboardEvent) => {
    const items = Array.from(wrap.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])
    const at = items.indexOf(document.activeElement as HTMLElement)
    const go = (n: number) => { e.preventDefault(); items[(n + items.length) % items.length]?.focus() }
    if (e.key === 'ArrowDown') go(at + 1)
    else if (e.key === 'ArrowUp') go(at - 1)
    else if (e.key === 'Home') go(0)
    else if (e.key === 'End') go(items.length - 1)
    else if (e.key === 'Tab') setOpen(false)
  }
  const choose = (fn: () => void) => () => { setOpen(false); fn() }

  return (
    <div className="menu-wrap" ref={wrap}>
      <button ref={trigger} type="button" className="ghost more" aria-haspopup="menu"
        aria-expanded={open} aria-controls={open ? menuId : undefined}
        aria-label={`More actions for ${code}`} onClick={() => setOpen((o) => !o)}>
        <span aria-hidden="true">⋯</span>
      </button>
      {open && (
        <div id={menuId} role="menu" className="menu" aria-label={`Actions for ${code}`} onKeyDown={onMenuKey}>
          {onQr && (
            <button type="button" role="menuitem" aria-label={`QR code for ${code}`}
              onClick={choose(onQr)}>QR code</button>
          )}
          <button type="button" role="menuitem" aria-label={`Edit ${code}`}
            onClick={choose(onEdit)}>Edit</button>
          <button type="button" role="menuitem" className="danger-item" aria-label={`Delete ${code}`}
            onClick={choose(onDelete)}>Delete</button>
        </div>
      )}
    </div>
  )
}

/**
 * Edit + Delete for one of my links, with their dialogs. With `onQr` (the dashboard list) they
 * live in a "More actions" menu together with the QR toggle; without it they are plain buttons.
 */
export function LinkActions({ link, onUpdated, onDeleted, onQr }: {
  link: Link; onUpdated: (l: Link) => void; onDeleted: (code: string) => void
  onQr?: () => void
}) {
  const [open, setOpen] = useState<'edit' | 'delete' | null>(null)
  const close = () => setOpen(null)
  return (
    <>
      {onQr ? (
        <ActionsMenu code={link.code} onQr={onQr}
          onEdit={() => setOpen('edit')} onDelete={() => setOpen('delete')} />
      ) : (
        <>
          <button type="button" className="ghost" aria-label={`Edit ${link.code}`}
            onClick={() => setOpen('edit')}>Edit</button>
          <button type="button" className="ghost" aria-label={`Delete ${link.code}`}
            onClick={() => setOpen('delete')}>Delete</button>
        </>
      )}
      {open === 'edit' && (
        <EditDialog link={link} onClose={close} onSaved={(l) => { close(); onUpdated(l) }} />
      )}
      {open === 'delete' && (
        <DeleteDialog link={link} onClose={close} onDeleted={(c) => { close(); onDeleted(c) }} />
      )}
    </>
  )
}
