import { useState, type FormEvent } from 'react'
import {
  API_KEY_SCOPES, EXPIRY_OPTIONS, SCOPE_HELP, createApiKey,
  type ApiKey, type ApiKeyScope, type CreatedApiKey,
} from '../api-keys'
import { CopyButton } from './CopyButton'
import { Modal } from './LinkActions'

const noop = () => {}

/**
 * Two steps in one dialog. Step 1 is the form. Step 2 shows the full key, which the server
 * returns only once and never stores: the dialog can't be dismissed by Escape or a backdrop
 * click, only by the explicit "I have saved it" button, so a stray click can't lose the key.
 * The secret lives only in this component's state and is dropped when the dialog closes.
 */
export default function CreateKeyDialog({ onClose, onCreated }: {
  onClose: () => void
  /** Called once the user confirmed they saved the key; gets the list row (no secret). */
  onCreated: (key: ApiKey) => void
}) {
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState<ApiKeyScope[]>(['links:read'])
  const [days, setDays] = useState<number | null>(90)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [created, setCreated] = useState<CreatedApiKey | null>(null)

  const toggle = (s: ApiKeyScope) =>
    setScopes((cur) => (cur.includes(s) ? cur.filter((x) => x !== s) : [...cur, s]))

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return setError('Give the key a name.')
    if (scopes.length === 0) return setError('Choose at least one scope.')
    setBusy(true)
    setError(null)
    try {
      setCreated(await createApiKey({ name: name.trim(), scopes, expires_in_days: days }))
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (created) {
    const { key, ...row } = created
    const done = () => {
      setCreated(null) // drop the secret from state before closing
      onCreated(row)
    }
    return (
      <Modal label="API key created" onClose={noop}>
        <h3>Copy your new key</h3>
        <p className="hint">
          This is the only time the full key is shown. Store it somewhere safe; if you lose it,
          revoke it and create a new one.
        </p>
        <div className="key-reveal">
          <code data-testid="new-key">{key}</code>
          <CopyButton text={key} />
        </div>
        <div className="row actions">
          <button type="button" onClick={done} autoFocus>I have saved it</button>
        </div>
      </Modal>
    )
  }

  return (
    <Modal label="Create API key" onClose={busy ? noop : onClose}>
      <h3>Create API key</h3>
      <form className="stack" onSubmit={submit}>
        <label>
          Name
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={100}
            placeholder="e.g. laptop CLI" autoFocus />
        </label>
        <fieldset className="scopes">
          <legend>Scopes</legend>
          {API_KEY_SCOPES.map((s) => (
            <label key={s} className="inline">
              <input type="checkbox" checked={scopes.includes(s)} onChange={() => toggle(s)} />
              <span><code>{s}</code> <span className="hint">{SCOPE_HELP[s]}</span></span>
            </label>
          ))}
        </fieldset>
        <label>
          Expires
          <select value={days === null ? 'never' : String(days)}
            onChange={(e) => setDays(e.target.value === 'never' ? null : Number(e.target.value))}>
            {EXPIRY_OPTIONS.map((o) => (
              <option key={o.label} value={o.days === null ? 'never' : String(o.days)}>{o.label}</option>
            ))}
          </select>
        </label>
        {error && <p role="alert" className="error">{error}</p>}
        <div className="row actions">
          <button type="submit" disabled={busy}>{busy ? 'Creating…' : 'Create key'}</button>
          <button type="button" className="ghost" onClick={onClose} disabled={busy}>Cancel</button>
        </div>
      </form>
    </Modal>
  )
}
