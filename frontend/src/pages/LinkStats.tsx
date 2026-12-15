import { useEffect, useState } from 'react'
import {
  Link as RouterLink, Navigate, useLocation, useNavigate, useParams, useSearchParams,
} from 'react-router'
import {
  ApiError, getLink, getLinkStats, STATS_RANGES,
  type Bucket, type Link, type LinkStats, type StatsRange,
} from '../api'
import { AccessBadges } from '../components/AccessBadges'
import { CopyButton } from '../components/CopyButton'
import { FlagBadge } from '../components/FlagBadge'
import { LinkActions } from '../components/LinkActions'
import { LineChart } from '../components/LineChart'
import { QrCode } from '../components/QrCode'
import { shortHost } from '../links'
import { useAuth } from '../useAuth'

const parseDomainId = (v: string | null): number | undefined => {
  const n = Number(v)
  return v && Number.isInteger(n) && n > 0 ? n : undefined
}

const parseRange = (v: string | null): StatsRange =>
  STATS_RANGES.find((r) => String(r) === v) ?? 7

function Breakdown({ title, items, total }: { title: string; items: Bucket[]; total: number }) {
  return (
    <section aria-label={title} className="breakdown">
      <h2>{title}</h2>
      {items.length === 0 ? (
        <p className="hint">No data</p>
      ) : (
        <ul>
          {items.map((b) => {
            const pct = total > 0 ? Math.round((b.count / total) * 100) : 0
            return (
              <li key={b.name}>
                <span className="bar" style={{ width: `${pct}%` }} aria-hidden="true" />
                <span className="name">{b.name}</span>
                <span className="clicks">{b.count}</span>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

export default function LinkStatsPage() {
  const { code = '' } = useParams()
  const { user } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const days = parseRange(params.get('days'))
  // Set by the dashboard so a code I own on several domains resolves to the right link.
  const domainId = parseDomainId(params.get('domain_id'))
  const [link, setLink] = useState<Link | null>(null)
  const [stats, setStats] = useState<LinkStats | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!user) return
    let live = true
    getLink(code, domainId).then(
      (l) => { if (live) setLink(l) },
      (e: Error) => { if (live) setError(e instanceof ApiError && e.status === 404 ? 'Link not found.' : e.message) },
    )
    return () => { live = false }
  }, [user, code, domainId])

  useEffect(() => {
    if (!user) return
    let live = true
    getLinkStats(code, days, domainId).then(
      (s) => { if (live) { setStats(s); setError(null) } },
      (e: Error) => { if (live) setError(e instanceof ApiError && e.status === 404 ? 'Link not found.' : e.message) },
    )
    return () => { live = false }
  }, [user, code, days, domainId])

  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (!user) return <Navigate to="/app/login" replace state={{ from: location.pathname, expired: true }} />

  const setDays = (d: StatsRange) => setParams((p) => {
    const next = new URLSearchParams(p)
    if (d === 7) next.delete('days')
    else next.set('days', String(d))
    return next
  }, { replace: true })
  const current = stats?.days === days ? stats : null

  return (
    <section className="stats">
      <p className="back"><RouterLink to="/app/dashboard">← My links</RouterLink></p>
      <div className="page-head"><h1>Link stats</h1></div>
      {link ? (
        <div className="card row title">
          <div className="meta">
            <a href={link.short_url} target="_blank" rel="noreferrer" className="short">
              {shortHost(link.short_url)}
            </a>
            <span className="long" title={link.url}>{link.url}</span>
            <span className="link-badges">
              <FlagBadge link={link} />
              <AccessBadges link={link} />
            </span>
          </div>
          <span className="clicks">{link.clicks} clicks all time</span>
          <CopyButton text={link.short_url} />
          <LinkActions link={link} onUpdated={setLink}
            onDeleted={(c) => navigate('/app/dashboard', { state: { flash: `Deleted ${c}.` } })} />
        </div>
      ) : (
        !error && <p className="hint">{code}</p>
      )}

      {error && <p role="alert" className="error">{error}</p>}

      {link && !error && (
        <section aria-label="QR code" className="card qr-section">
          <h2>QR code</h2>
          <p className="hint">Scans are counted under the source “qr”.</p>
          <QrCode code={link.code} domainId={link.domain_id} />
        </section>
      )}

      {!error && (
        <>
          <div className="row range" role="group" aria-label="Range">
            {STATS_RANGES.map((r) => (
              <button key={r} type="button" className="ghost" aria-pressed={r === days}
                onClick={() => setDays(r)}>{r} days</button>
            ))}
          </div>

          {!current ? (
            <p className="hint" role="status">Loading stats…</p>
          ) : (
            <div className="card">
              <h2>Clicks</h2>
              <p className="total">
                <strong data-testid="stats-total">{current.total}</strong> in the last {current.days} days
                {current.bots > 0 && <span className="clicks"> · {current.bots} bot visits not counted</span>}
              </p>
              <p className="hint">
                Built from each click's time, referring site (domain only), device, browser and OS type,
                and the link's <code>?src=</code> tag if it has one. No IP addresses or cookies.
              </p>
              <LineChart data={current.by_day} />
              <div className="breakdowns">
                <Breakdown title="Referrers" items={current.referrers} total={current.total} />
                <Breakdown title="Sources" items={current.sources} total={current.total} />
                <Breakdown title="Devices" items={current.devices} total={current.total} />
                <Breakdown title="Browsers" items={current.browsers} total={current.total} />
                <Breakdown title="OS" items={current.os} total={current.total} />
              </div>
            </div>
          )}
        </>
      )}
    </section>
  )
}
