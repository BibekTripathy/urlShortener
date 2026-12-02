import type { Link } from '../api'
import { CopyButton } from './CopyButton'

const fmtDate = (iso: string) => {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString()
}

export function LinkList({ links, title, showDate = false }: { links: Link[]; title: string; showDate?: boolean }) {
  if (links.length === 0) return null
  return (
    <section aria-label={title}>
      <h2>{title}</h2>
      <ul className="links">
        {links.map((l) => (
          <li key={l.code}>
            <div className="meta">
              <a href={l.short_url} target="_blank" rel="noreferrer" className="short">
                {l.short_url.replace(/^https?:\/\//, '')}
              </a>
              <span className="long" title={l.url}>{l.url}</span>
            </div>
            {showDate && <time className="clicks" dateTime={l.created_at}>{fmtDate(l.created_at)}</time>}
            <span className="clicks">{l.clicks} clicks</span>
            <CopyButton text={l.short_url} />
          </li>
        ))}
      </ul>
    </section>
  )
}
