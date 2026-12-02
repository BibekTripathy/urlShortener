import { useEffect, useState, type FormEvent } from 'react'
import { Navigate, useLocation } from 'react-router'
import {
  addDomain, ApiError, deleteDomain, listDomains, verifyDomain, type Domain, type DomainList,
} from '../api'
import { CopyButton } from '../components/CopyButton'
import { Modal } from '../components/LinkActions'
import { useAuth } from '../useAuth'

function DnsRecord({ type, name, value }: { type: string; name: string; value: string }) {
  return (
    <tr>
      <td>{type}</td>
      <td><code>{name}</code> <CopyButton text={name} /></td>
      <td><code>{value}</code> <CopyButton text={value} /></td>
    </tr>
  )
}

/** The two records that verify a domain: TXT ownership token + CNAME to the service. */
function DnsInstructions({ domain }: { domain: Domain }) {
  return (
    <div className="dns">
      <p className="hint">Add these DNS records at your DNS provider, then press Verify:</p>
      <table aria-label={`DNS records for ${domain.hostname}`}>
        <thead>
          <tr><th>Type</th><th>Name</th><th>Value</th></tr>
        </thead>
        <tbody>
          <DnsRecord type="TXT" name={domain.txt_name} value={domain.txt_value} />
          <DnsRecord type="CNAME" name={domain.hostname} value={domain.cname_target} />
        </tbody>
      </table>
      <p className="hint">
        An apex domain that can't have a CNAME may use A/AAAA records pointing at the same
        addresses as <code>{domain.cname_target}</code> instead. DNS changes can take a while to
        propagate.
      </p>
    </div>
  )
}

/**
 * Two-step delete: a plain confirm first; if the server says the domain still has links
 * (409), a second, explicit confirmation before deleting them permanently.
 */
function DeleteDomainDialog({ domain, onClose, onDeleted }: {
  domain: Domain; onClose: () => void; onDeleted: (id: number) => void
}) {
  const [hasLinks, setHasLinks] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const run = async (deleteLinks: boolean) => {
    setBusy(true)
    setError(null)
    try {
      await deleteDomain(domain.id, deleteLinks)
      onDeleted(domain.id)
    } catch (err) {
      if (!deleteLinks && err instanceof ApiError && err.status === 409) setHasLinks(true)
      else setError((err as Error).message)
      setBusy(false)
    }
  }

  return (
    <Modal label={`Delete ${domain.hostname}`} onClose={onClose}>
      {hasLinks ? (
        <>
          <h3>{domain.hostname} still has links</h3>
          <p className="error" role="alert">
            Deleting this domain will <strong>permanently delete all of its short links</strong> and
            their click stats. This cannot be undone.
          </p>
        </>
      ) : (
        <>
          <h3>Delete {domain.hostname}?</h3>
          <p className="hint">Short links on this domain stop working.</p>
        </>
      )}
      {error && <p role="alert" className="error">{error}</p>}
      <div className="row actions">
        <button type="button" className="danger" disabled={busy} onClick={() => run(hasLinks)}>
          {busy ? 'Deleting…' : hasLinks ? 'Delete domain and its links' : 'Delete'}
        </button>
        <button type="button" className="ghost" onClick={onClose} autoFocus>Cancel</button>
      </div>
    </Modal>
  )
}

function DomainItem({ domain, onChange, onDeleted }: {
  domain: Domain; onChange: (d: Domain) => void; onDeleted: (id: number) => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)

  const verify = async () => {
    setBusy(true)
    setError(null)
    try {
      onChange(await verifyDomain(domain.id))
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <li aria-label={domain.hostname}>
      <div className="row domain-head">
        <strong className="host">{domain.hostname}</strong>
        <span className={domain.verified ? 'badge ok' : 'badge'}>
          {domain.verified ? 'Verified' : 'Not verified'}
        </span>
        {!domain.verified && (
          <button type="button" className="ghost" disabled={busy} onClick={verify}
            aria-label={`Verify ${domain.hostname}`}>
            {busy ? 'Checking…' : 'Verify'}
          </button>
        )}
        <button type="button" className="ghost" onClick={() => setConfirming(true)}
          aria-label={`Delete ${domain.hostname}`}>Delete</button>
      </div>
      {error && <p role="alert" className="error">{error}</p>}
      {!domain.verified && <DnsInstructions domain={domain} />}
      {confirming && (
        <DeleteDomainDialog domain={domain} onClose={() => setConfirming(false)}
          onDeleted={(id) => { setConfirming(false); onDeleted(id) }} />
      )}
    </li>
  )
}

export default function Domains() {
  const { user } = useAuth()
  const location = useLocation()
  const [data, setData] = useState<DomainList | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [hostname, setHostname] = useState('')
  const [addError, setAddError] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    if (!user) return
    let live = true
    listDomains().then(
      (d) => { if (live) { setData(d); setLoadError(null) } },
      (e: Error) => { if (live) setLoadError(e.message) },
    )
    return () => { live = false }
  }, [user])

  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (!user) return <Navigate to="/app/login" replace state={{ from: location.pathname, expired: true }} />

  const add = async (e: FormEvent) => {
    e.preventDefault()
    setAdding(true)
    setAddError(null)
    setNotice(null)
    try {
      const d = await addDomain(hostname.trim())
      setData((prev) => prev && { ...prev, items: [...prev.items, d] })
      setHostname('')
    } catch (err) {
      setAddError((err as Error).message)
    } finally {
      setAdding(false)
    }
  }

  const replace = (d: Domain) =>
    setData((prev) => prev && { ...prev, items: prev.items.map((x) => (x.id === d.id ? d : x)) })
  const remove = (id: number) => {
    const gone = data?.items.find((x) => x.id === id)
    setData((prev) => prev && { ...prev, items: prev.items.filter((x) => x.id !== id) })
    if (gone) setNotice(`Deleted ${gone.hostname}.`)
  }

  return (
    <section className="domains">
      {notice && <p role="status" className="notice">{notice}</p>}
      <div className="page-head"><h1>Custom domains</h1></div>
      <p className="hint">
        Serve your short links from your own domain. Links on the default
        host{data ? <> (<code>{data.primary.hostname}</code>)</> : null} keep working as before.
      </p>

      <form onSubmit={add} className="card" noValidate>
        <div className="row">
          <input aria-label="Hostname" placeholder="go.example.com" value={hostname}
            onChange={(e) => setHostname(e.target.value)} />
          <button type="submit" disabled={adding || !hostname.trim()}>
            {adding ? 'Adding…' : 'Add domain'}
          </button>
        </div>
        {addError && <p role="alert" className="error">{addError}</p>}
      </form>

      {loadError && <p role="alert" className="error">{loadError}</p>}
      {!data && !loadError && <p className="hint" role="status">Loading domains…</p>}
      {data && data.items.length === 0 && <p className="hint">No custom domains yet.</p>}
      {data && data.items.length > 0 && (
        <ul className="domain-list" aria-label="My domains">
          {data.items.map((d) => (
            <DomainItem key={d.id} domain={d} onChange={replace} onDeleted={remove} />
          ))}
        </ul>
      )}
    </section>
  )
}
