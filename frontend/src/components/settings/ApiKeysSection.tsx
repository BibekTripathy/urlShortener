import { useEffect, useState } from 'react'
import {
  MAX_ACTIVE_KEYS, keyStatus, listApiKeys, revokeApiKey, type ApiKey,
} from '../../api-keys'
import CreateKeyDialog from '../CreateKeyDialog'
import { Modal } from '../LinkActions'
import './ApiKeysSection.css'

const fmt = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString() : null)

function RevokeDialog({ apiKey, onClose, onRevoked }: {
  apiKey: ApiKey; onClose: () => void; onRevoked: (id: number) => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const confirm = async () => {
    setBusy(true)
    setError(null)
    try {
      await revokeApiKey(apiKey.id)
      onRevoked(apiKey.id)
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }
  return (
    <Modal label={`Revoke ${apiKey.name}`} onClose={onClose}>
      <h3>Revoke “{apiKey.name}”?</h3>
      <p className="hint">
        Anything using <code>shrt_{apiKey.prefix}_…</code> stops working immediately. This can't be undone.
      </p>
      {error && <p role="alert" className="error">{error}</p>}
      <div className="row actions">
        <button type="button" className="danger" disabled={busy} onClick={confirm}>
          {busy ? 'Revoking…' : 'Revoke'}
        </button>
        <button type="button" className="ghost" onClick={onClose} autoFocus>Cancel</button>
      </div>
    </Modal>
  )
}

export default function ApiKeysSection() {
  const [keys, setKeys] = useState<ApiKey[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [revoking, setRevoking] = useState<ApiKey | null>(null)

  useEffect(() => {
    let live = true
    listApiKeys().then(
      (k) => { if (live) { setKeys(k); setError(null) } },
      (e: Error) => { if (live) setError(e.message) },
    )
    return () => { live = false }
  }, [])

  const active = (keys ?? []).filter((k) => keyStatus(k) === 'active').length

  return (
    <section aria-labelledby="api-keys-heading" className="api-keys">
      <div className="section-head">
        <h2 id="api-keys-heading">API keys</h2>
        <button type="button" onClick={() => setCreating(true)} disabled={active >= MAX_ACTIVE_KEYS}>
          Create key
        </button>
      </div>
      <p className="hint">
        Use a key as <code>Authorization: Bearer shrt_…</code> to manage your links from scripts.
        Keys can only reach link endpoints, never your account or domains.
      </p>
      {error && <p role="alert" className="error">{error}</p>}
      {keys === null && !error && <p className="hint" role="status">Loading…</p>}
      {keys !== null && keys.length === 0 && <p className="hint">No API keys yet.</p>}
      {keys !== null && keys.length > 0 && (
        <div className="card table-card">
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr><th>Name</th><th>Key</th><th>Scopes</th><th>Last used</th><th>Expires</th><th>Status</th><th /></tr>
              </thead>
              <tbody>
                {keys.map((k) => {
                  const status = keyStatus(k)
                  return (
                    <tr key={k.id} className={status === 'active' ? '' : 'key-inactive'}>
                      <td>{k.name}</td>
                      <td><code>shrt_{k.prefix}_…</code></td>
                      <td>{k.scopes.join(', ')}</td>
                      <td>{fmt(k.last_used_at) ?? 'Never'}</td>
                      <td>{fmt(k.expires_at) ?? 'Never'}</td>
                      <td><span className={`key-status ${status}`}>{status}</span></td>
                      <td>
                        {status === 'active' && (
                          <button type="button" className="ghost" aria-label={`Revoke ${k.name}`}
                            onClick={() => setRevoking(k)}>Revoke</button>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {creating && (
        <CreateKeyDialog
          onClose={() => setCreating(false)}
          onCreated={(k) => { setCreating(false); setKeys((cur) => [k, ...(cur ?? [])]) }}
        />
      )}
      {revoking && (
        <RevokeDialog
          apiKey={revoking}
          onClose={() => setRevoking(null)}
          onRevoked={(id) => {
            setRevoking(null)
            setKeys((cur) => (cur ?? []).map((k) => (k.id === id ? { ...k, revoked_at: new Date().toISOString() } : k)))
          }}
        />
      )}
    </section>
  )
}
