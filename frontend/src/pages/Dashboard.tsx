import { useEffect, useMemo, useState } from 'react'
import { Navigate, useLocation } from 'react-router'
import { EXPORT_CSV_URL, listLinks, type Link, type LinkPage } from '../api'
import { useAuth } from '../useAuth'
import { LinkList } from '../components/LinkList'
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
  const [deleted, setDeleted] = useState<string | null>(null)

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
    setDeleted(l.code)
    // The last row of a later page went away: step back so the list isn't empty.
    if (page > 0 && data?.items.length === 1) setPage((p) => p - 1)
  }

  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (!user) return <Navigate to="/app/login" replace state={{ from: location.pathname, expired: true }} />

  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1

  return (
    <section className="dashboard">
      {deleted ? <p role="status" className="notice">Deleted {deleted}.</p>
        : flash && <p role="status" className="notice">{flash}</p>}
      <h2>My links{data ? ` (${data.total})` : ''}</h2>
      <div className="row toolbar">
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

      {error && <p role="alert" className="error">{error}</p>}
      {!data && !error && <p className="hint" role="status">Loading links…</p>}
      {data && data.total === 0 && <p className="hint">No links yet. Shorten one from the home page.</p>}
      {data && data.total > 0 && shown.length === 0 && <p className="hint">No links match “{query}”.</p>}
      <LinkList links={shown} title="Links" showDate showStats showQr
        onUpdated={onUpdated} onDeleted={onDeleted} />

      {data && data.total > PAGE_SIZE && (
        <nav className="row pager" aria-label="Pagination">
          <button type="button" className="ghost" disabled={page === 0}
            onClick={() => setPage((p) => p - 1)}>Previous</button>
          <span className="clicks">Page {page + 1} of {pages}</span>
          <button type="button" className="ghost" disabled={page + 1 >= pages}
            onClick={() => setPage((p) => p + 1)}>Next</button>
        </nav>
      )}
    </section>
  )
}
