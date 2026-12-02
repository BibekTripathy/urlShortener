import { useEffect, useMemo, useState } from 'react'
import { Navigate, useLocation } from 'react-router'
import { EXPORT_CSV_URL, listLinks, type Link, type LinkPage } from '../api'
import { useAuth } from '../useAuth'
import { LinkList } from '../components/LinkList'
import { ShortenForm } from '../components/ShortenForm'
import { linkKey } from '../links'

export const PAGE_SIZE = 20

type Sort = 'newest' | 'oldest' | 'clicks-desc' | 'clicks-asc'

const SORTERS: Record<Sort, (a: LinkPage['items'][number], b: LinkPage['items'][number]) => number> = {
  newest: (a, b) => b.created_at.localeCompare(a.created_at),
  oldest: (a, b) => a.created_at.localeCompare(b.created_at),
  'clicks-desc': (a, b) => b.clicks - a.clicks,
  'clicks-asc': (a, b) => a.clicks - b.clicks,
}

export default function Dashboard() {
  const { user } = useAuth()
  const location = useLocation()
  const flash = (location.state as { flash?: string } | null)?.flash
  const [page, setPage] = useState(0)
  const [data, setData] = useState<LinkPage | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState<Sort>('newest')
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    if (!user) return
    let live = true
    listLinks(PAGE_SIZE, page * PAGE_SIZE).then(
      (d) => { if (live) { setData(d); setError(null) } },
      (e: Error) => { if (live) setError(e.message) },
    )
    return () => { live = false }
  }, [user, page])

  // Search and sort apply to the page that was loaded (client side).
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase()
    const items = data?.items ?? []
    const filtered = q
      ? items.filter((l) => l.code.toLowerCase().includes(q) || l.url.toLowerCase().includes(q))
      : items
    return [...filtered].sort(SORTERS[sort])
  }, [data, query, sort])

  const onUpdated = (l: Link) =>
    setData((d) => d && { ...d, items: d.items.map((x) => (linkKey(x) === linkKey(l) ? l : x)) })
  const onDeleted = (l: Link) => {
    setData((d) => d && { items: d.items.filter((x) => linkKey(x) !== linkKey(l)), total: d.total - 1 })
    setNotice(`Deleted ${l.code}.`)
    // The last row of a later page went away: step back so the list isn't empty.
    if (page > 0 && data?.items.length === 1) setPage((p) => p - 1)
  }

  const onCreated = (l: Link) => {
    setNotice(`Created ${l.short_url.replace(/^https?:\/\//, '')}.`)
    if (page > 0) { setPage(0); return } // the first page reloads and includes the new link
    setData((d) => ({
      items: [l, ...(d?.items.filter((x) => linkKey(x) !== linkKey(l)) ?? [])],
      total: (d?.total ?? 0) + 1,
    }))
  }

  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (!user) return <Navigate to="/app/login" replace state={{ from: location.pathname, expired: true }} />

  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1
  // Only the loaded page is available (no extra endpoints), so these two say so.
  const pageClicks = data?.items.reduce((sum, l) => sum + l.clicks, 0) ?? 0
  const top = data?.items.reduce<Link | null>((b, l) => (!b || l.clicks > b.clicks ? l : b), null)
  const topLink = top && top.clicks > 0 ? top : null
  const message = notice ?? flash

  return (
    <section className="dashboard">
      <div className="page-head"><h1>Links</h1></div>
      {message && <p role="status" className="notice">{message}</p>}

      <ShortenForm onCreated={onCreated} />

      <section aria-label="Summary" className="stat-cards">
        <dl>
          <div className="stat-card">
            <dt>Links</dt>
            <dd className="value">{data ? data.total : '—'}</dd>
            <dd className="note">total</dd>
          </div>
          <div className="stat-card">
            <dt>Clicks</dt>
            <dd className="value">{data ? pageClicks : '—'}</dd>
            <dd className="note">all time, on this page</dd>
          </div>
          <div className="stat-card">
            <dt>Top link</dt>
            <dd className="value top" title={topLink?.url}>{topLink ? topLink.code : '—'}</dd>
            <dd className="note">{topLink ? `${topLink.clicks} clicks, on this page` : 'on this page'}</dd>
          </div>
        </dl>
      </section>

      <div className="card table-card">
        <div className="card-head">
          <h2>My links{data ? ` (${data.total})` : ''}</h2>
          <div className="toolbar">
            <input type="search" aria-label="Search links" placeholder="Search code or URL"
              value={query} onChange={(e) => setQuery(e.target.value)} />
            <select aria-label="Sort by" value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
              <option value="newest">Newest first</option>
              <option value="oldest">Oldest first</option>
              <option value="clicks-desc">Most clicks</option>
              <option value="clicks-asc">Fewest clicks</option>
            </select>
            <a className="btn ghost" href={EXPORT_CSV_URL} download="links.csv">Export CSV</a>
          </div>
        </div>

        {error && <p role="alert" className="error pad">{error}</p>}
        {!data && !error && <p className="hint pad" role="status">Loading links…</p>}
        {data && data.total === 0 && <p className="hint pad">No links yet. Paste a URL above to create one.</p>}
        {data && data.total > 0 && shown.length === 0 && <p className="hint pad">No links match “{query}”.</p>}
        <LinkList links={shown} title="Links" onUpdated={onUpdated} onDeleted={onDeleted} />

        {data && data.total > PAGE_SIZE && (
          <nav className="pager" aria-label="Pagination">
            <button type="button" className="ghost" disabled={page === 0}
              onClick={() => setPage((p) => p - 1)}>Previous</button>
            <span className="muted">Page {page + 1} of {pages}</span>
            <button type="button" className="ghost" disabled={page + 1 >= pages}
              onClick={() => setPage((p) => p + 1)}>Next</button>
          </nav>
        )}
      </div>
    </section>
  )
}
