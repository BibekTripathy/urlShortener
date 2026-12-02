import { useEffect, useState, type FormEvent } from 'react'
import { createLink, listDomains, type Link } from '../api'

interface DomainChoice { id: number; hostname: string }

export function ShortenForm({ onCreated }: { onCreated: (l: Link) => void }) {
  const [url, setUrl] = useState('')
  const [alias, setAlias] = useState('')
  const [days, setDays] = useState('')
  const [showOpts, setShowOpts] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // Primary host first, then my verified custom domains (unverified ones can't be used).
  const [domains, setDomains] = useState<DomainChoice[]>([])
  const [domainId, setDomainId] = useState<number | null>(null)

  useEffect(() => {
    let live = true
    listDomains().then(
      (d) => {
        if (!live) return
        setDomains([d.primary, ...d.items.filter((x) => x.verified)])
        setDomainId(d.primary.id)
      },
      () => { /* no picker: links go on the primary host */ },
    )
    return () => { live = false }
  }, [])
  const primaryId = domains[0]?.id

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    setBusy(true)
    try {
      const link = await createLink({
        url: url.trim(),
        alias: alias.trim() || undefined,
        expires_in_days: days ? Number(days) : undefined,
        domain_id: domainId !== null && domainId !== primaryId ? domainId : undefined,
      })
      onCreated(link)
      setUrl('')
      setAlias('')
      setDays('')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={submit} className="card" noValidate>
      {domains.length > 1 && (
        <label className="domain-pick">
          Domain
          <select value={domainId ?? ''} onChange={(e) => setDomainId(Number(e.target.value))}>
            {domains.map((d) => <option key={d.id} value={d.id}>{d.hostname}</option>)}
          </select>
        </label>
      )}
      <div className="row">
        <input
          type="url"
          placeholder="https://your-long-link.com/goes/here"
          aria-label="Long URL"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          required
          autoFocus
        />
        <button type="submit" disabled={busy || !url.trim()}>
          {busy ? 'Shortening…' : 'Shorten'}
        </button>
      </div>

      <button type="button" className="link" onClick={() => setShowOpts((v) => !v)}
        aria-expanded={showOpts}>
        {showOpts ? '− Options' : '+ Options'}
      </button>

      {showOpts && (
        <div className="row opts">
          <label>
            Custom alias
            <input value={alias} onChange={(e) => setAlias(e.target.value)} placeholder="my-link" />
          </label>
          <label>
            Expires in (days)
            <input type="number" min={1} max={3650} value={days}
              onChange={(e) => setDays(e.target.value)} placeholder="never" />
          </label>
        </div>
      )}

      {error && <p role="alert" className="error">{error}</p>}
    </form>
  )
}
