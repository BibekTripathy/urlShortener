import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, Navigate, useLocation } from 'react-router'
import { ApiError } from '../api'
import {
  DISABLE_REASON_MAX, disableLink, dismissReports, enableLink, getReportDetail, listReportGroups,
  type ReportDetail, type ReportGroup, type ReportGroupPage, type ReportStatus,
} from '../api-admin'
import { Modal } from '../components/LinkActions'
import { useAuth } from '../useAuth'
import './Moderation.css'

const when = (iso: string) => new Date(iso).toLocaleString()
const groupKey = (g: ReportGroup) => `${g.host}/${g.code}`

function Categories({ counts }: { counts: Record<string, number> }) {
  return (
    <>
      {Object.entries(counts).map(([name, n]) => (
        <span key={name} className="badge muted">{name} ×{n}</span>
      ))}
    </>
  )
}

function DisableDialog({ group, onClose, onDone }: {
  group: ReportGroup; onClose: () => void; onDone: () => void
}) {
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (group.link_id === null) return
    setBusy(true)
    setError(null)
    try {
      await disableLink(group.link_id, reason.trim())
      onDone()
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }

  return (
    <Modal label={`Disable ${group.short_url}`} onClose={onClose}>
      <form onSubmit={submit}>
        <h3>Disable {group.short_url}?</h3>
        <p className="hint">
          Visitors get a "disabled by a moderator" page, and the owner is emailed the reason. The
          owner cannot undo this; only an admin can re-enable it.
        </p>
        <label htmlFor="disable-reason">Reason</label>
        <input id="disable-reason" value={reason} maxLength={DISABLE_REASON_MAX} required autoFocus
          onChange={(e) => setReason(e.target.value)} />
        {error && <p className="error" role="alert">{error}</p>}
        <div className="row actions">
          <button type="button" className="ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className="danger" disabled={busy || !reason.trim()}>
            {busy ? 'Disabling…' : 'Disable link'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

function GroupDetail({ group }: { group: ReportGroup }) {
  const [detail, setDetail] = useState<ReportDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    getReportDetail(group.host, group.code).then(
      (d) => { if (live) setDetail(d) },
      (e: Error) => { if (live) setError(e.message) },
    )
    return () => { live = false }
  }, [group.host, group.code])

  if (error) return <p className="error" role="alert">{error}</p>
  if (!detail) return <p className="hint" role="status">Loading…</p>
  return (
    <div className="report-detail">
      {detail.link && (
        <p className="hint">
          Destination: <code>{detail.link.url}</code>
          {detail.link.disabled && <> · disabled: {detail.link.disabled_reason}</>}
        </p>
      )}
      <ul>
        {detail.reports.map((r) => (
          <li key={r.id}>
            <span className="badge muted">{r.category}</span> <span className="hint">{when(r.created_at)}
              {r.reporter_email && <> · {r.reporter_email}</>} · {r.status}</span>
            {r.details && <p className="report-text">{r.details}</p>}
          </li>
        ))}
      </ul>
    </div>
  )
}

export default function AdminReports() {
  const { user } = useAuth()
  const location = useLocation()
  const [status, setStatus] = useState<ReportStatus>('open')
  const [groups, setGroups] = useState<ReportGroup[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState<{ status: number; message: string } | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [disabling, setDisabling] = useState<ReportGroup | null>(null)

  const apply = useCallback((page: ReportGroupPage, more: boolean) => {
    setError(null)
    setGroups((prev) => (more ? [...prev, ...page.groups] : page.groups))
    setCursor(page.next_cursor)
  }, [])
  const fail = useCallback((err: unknown) => {
    setError({ status: err instanceof ApiError ? err.status : 0, message: (err as Error).message })
  }, [])

  // Reload the first page, or append the next one when `more` is a cursor.
  const load = useCallback((more: string | null) =>
    listReportGroups(status, more).then((page) => apply(page, more !== null), fail)
      .finally(() => setLoaded(true)), [status, apply, fail])

  useEffect(() => {
    if (!user) return
    let live = true
    listReportGroups(status).then(
      (page) => { if (live) apply(page, false) },
      (err) => { if (live) fail(err) },
    ).finally(() => { if (live) setLoaded(true) })
    return () => { live = false }
  }, [user, status, apply, fail])

  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (!user) return <Navigate to="/app/login" replace state={{ from: location.pathname, expired: true }} />

  // Whatever changed, the queue is the truth: reload it instead of patching local state.
  const act = async (fn: () => Promise<unknown>) => {
    try { await fn(); await load(null) } catch (err) { fail(err) }
  }

  const needs2fa = error?.status === 403 && /two-factor/i.test(error.message)

  return (
    <section className="admin-reports">
      <div className="page-head">
        <h1>Abuse reports</h1>
        <select aria-label="Status" value={status} onChange={(e) => { setLoaded(false); setStatus(e.target.value as ReportStatus) }}>
          <option value="open">Open</option>
          <option value="actioned">Actioned</option>
          <option value="dismissed">Dismissed</option>
        </select>
      </div>

      {needs2fa && (
        <p className="notice" role="alert">
          Admin access requires two-factor authentication.{' '}
          <Link to="/app/settings">Set it up in Settings, Security</Link>.
        </p>
      )}
      {error && !needs2fa && (
        <p className="error" role="alert">
          {error.status === 403 ? 'You are not an admin.' : error.message}
        </p>
      )}

      {!error && loaded && groups.length === 0 && <p className="hint" role="status">No {status} reports.</p>}

      <ul className="report-groups">
        {groups.map((g) => {
          const key = groupKey(g)
          const expanded = open === key
          return (
            <li key={key} className="card" aria-label={g.short_url}>
              <div className="report-head">
                <strong>{g.short_url}</strong>
                {g.disabled && <span className="badge danger">Disabled</span>}
                <span className="badge">{g.count} {g.count === 1 ? 'report' : 'reports'}</span>
                <Categories counts={g.categories} />
              </div>
              <p className="hint">
                {g.link_id === null ? 'No such link (unknown or deleted code)' : <>
                  Points to {g.url_host ?? 'unknown host'} · owner {g.owner_email ?? 'none'}</>}
                {' '}· last report {when(g.last_at)}
              </p>
              {g.sample_details.map((d, i) => <p key={i} className="report-text">{d}</p>)}
              <div className="row actions">
                <button type="button" className="ghost" aria-expanded={expanded}
                  onClick={() => setOpen(expanded ? null : key)}>
                  {expanded ? 'Hide reports' : 'Show reports'}
                </button>
                {status === 'open' && (
                  <button type="button" className="ghost"
                    onClick={() => act(() => dismissReports(g.host, g.code))}>Dismiss</button>
                )}
                {g.link_id !== null && !g.disabled && (
                  <button type="button" className="danger" onClick={() => setDisabling(g)}>Disable</button>
                )}
                {g.link_id !== null && g.disabled && (
                  <button type="button" className="ghost"
                    onClick={() => act(() => enableLink(g.link_id as number))}>Re-enable</button>
                )}
              </div>
              {expanded && <GroupDetail group={g} />}
            </li>
          )
        })}
      </ul>

      {cursor && <button type="button" className="ghost" onClick={() => load(cursor)}>Load more</button>}

      {disabling && (
        <DisableDialog group={disabling} onClose={() => setDisabling(null)}
          onDone={() => { setDisabling(null); void load(null) }} />
      )}
    </section>
  )
}
