import { useEffect, useState, type FormEvent } from 'react'
import { Link as RouterLink } from 'react-router'
import { createLink, listDomains, type Link } from '../api'

interface DomainChoice { id: number; hostname: string }

// Mirrors the API's limits (backend/app/schemas.py: LINK_PASSWORD_MIN/MAX, MAX_CLICKS_LIMIT)
// so a mistake shows at once, before a round trip; the server still validates everything.
const PW_MIN = 4
const PW_MAX = 128
const MAX_CLICKS = 1_000_000

type AccessField = 'password' | 'maxClicks'

/** The first problem with the access options, or null. */
function accessProblem(password: string, maxClicks: string): { field: AccessField; message: string } | null {
  // Count code points like the server (Python len), not UTF-16 units: an emoji is one.
  const pwLength = Array.from(password).length
  if (password && (pwLength < PW_MIN || pwLength > PW_MAX)) {
    return { field: 'password', message: `Password must be ${PW_MIN}–${PW_MAX} characters.` }
  }
  const n = maxClicks.trim()
  if (n && (!/^\d+$/.test(n) || Number(n) < 1 || Number(n) > MAX_CLICKS)) {
    return { field: 'maxClicks', message: `Max clicks must be a whole number from 1 to ${MAX_CLICKS.toLocaleString('en-US')}.` }
  }
  return null
}

export function ShortenForm({ onCreated }: { onCreated: (l: Link) => void }) {
  const [url, setUrl] = useState('')
  const [alias, setAlias] = useState('')
  const [days, setDays] = useState('')
  const [password, setPassword] = useState('')
  const [maxClicks, setMaxClicks] = useState('')
  const [showOpts, setShowOpts] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [invalid, setInvalid] = useState<AccessField | null>(null)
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
    const problem = accessProblem(password, maxClicks)
    if (problem) {
      setError(problem.message)
      setInvalid(problem.field)
      setShowOpts(true) // the field may be hidden (options collapsed after typing)
      return
    }
    setError(null)
    setInvalid(null)
    setBusy(true)
    try {
      const link = await createLink({
        url: url.trim(),
        alias: alias.trim() || undefined,
        expires_in_days: days ? Number(days) : undefined,
        domain_id: domainId !== null && domainId !== primaryId ? domainId : undefined,
        // Only sent when set. The password is not trimmed: spaces are valid characters.
        password: password || undefined,
        max_clicks: maxClicks.trim() ? Number(maxClicks.trim()) : undefined,
      })
      onCreated(link)
      setUrl('')
      setAlias('')
      setDays('')
      setPassword('')
      setMaxClicks('')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong')
    } finally {
      setBusy(false)
    }
  }

  const invalidProps = (field: AccessField) =>
    invalid === field ? { 'aria-invalid': true, 'aria-describedby': 'create-error' } : {}

  return (
    <form onSubmit={submit} className="card create-bar" noValidate>
      <div className="create-row">
        <input
          type="url"
          placeholder="Paste a long URL to shorten"
          aria-label="Long URL"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          required
        />
        <button type="submit" disabled={busy || !url.trim()}>
          {busy ? 'Creating…' : 'Create'}
        </button>
      </div>

      <div className="create-meta">
        {domains.length > 1 && (
          <label className="domain-pick">
            Domain
            <select value={domainId ?? ''} onChange={(e) => setDomainId(Number(e.target.value))}>
              {domains.map((d) => <option key={d.id} value={d.id}>{d.hostname}</option>)}
            </select>
          </label>
        )}
        <button type="button" className="link" onClick={() => setShowOpts((v) => !v)}
          aria-expanded={showOpts} aria-controls="create-options">
          More options
        </button>
      </div>

      {showOpts && (
        <div id="create-options" className="opts">
          <label>
            Custom alias
            <input value={alias} onChange={(e) => setAlias(e.target.value)} placeholder="my-link" />
          </label>
          <label>
            Expires in (days)
            <input type="number" min={1} max={3650} value={days}
              onChange={(e) => setDays(e.target.value)} placeholder="never" />
          </label>
          <label>
            Password
            {/* new-password: stops the browser from filling in the account password saved
                for this site (it may offer to generate one instead). */}
            <input type="password" autoComplete="new-password" value={password}
              onChange={(e) => setPassword(e.target.value)} placeholder="none"
              {...invalidProps('password')} />
          </label>
          <label>
            Max clicks
            {/* Text + numeric keyboard rather than type="number": a number input reports
                junk such as "-" as an empty value, which would silently mean "unlimited". */}
            <input inputMode="numeric" value={maxClicks}
              onChange={(e) => setMaxClicks(e.target.value)} placeholder="unlimited"
              {...invalidProps('maxClicks')} />
          </label>
        </div>
      )}

      <p className="hint">
        We count clicks without storing IP addresses or setting cookies: only the time, referring
        site, device/browser type and the <code>?src=</code> tag if the link has one.{' '}
        <RouterLink to="/app/privacy">What we collect</RouterLink>
      </p>

      {error && <p id="create-error" role="alert" className="error">{error}</p>}
    </form>
  )
}
