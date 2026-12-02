import { useState } from 'react'
import { Link as RouterLink } from 'react-router'
import type { Link } from '../api'
import { CopyButton } from './CopyButton'
import { LinkActions } from './LinkActions'
import { QrCode } from './QrCode'

const fmtDate = (iso: string) => {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString()
}

export function LinkList({
  links, title, showDate = false, showStats = false, showQr = false, onUpdated, onDeleted,
}: {
  links: Link[]; title: string; showDate?: boolean; showStats?: boolean; showQr?: boolean
  /** When both are given, each row gets Edit and Delete buttons. */
  onUpdated?: (l: Link) => void; onDeleted?: (code: string) => void
}) {
  const [qrOpen, setQrOpen] = useState<string | null>(null)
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
            {showStats && (
              <RouterLink to={`/app/links/${encodeURIComponent(l.code)}`} className="stats-link"
                aria-label={`Stats for ${l.code}`}>Stats</RouterLink>
            )}
            {showQr && (
              <button type="button" className="ghost" aria-expanded={qrOpen === l.code}
                aria-label={`QR code for ${l.code}`}
                onClick={() => setQrOpen((c) => (c === l.code ? null : l.code))}>QR</button>
            )}
            <CopyButton text={l.short_url} />
            {onUpdated && onDeleted && (
              <LinkActions link={l} onUpdated={onUpdated} onDeleted={onDeleted} />
            )}
            {showQr && qrOpen === l.code && (
              <div className="qr-panel"><QrCode code={l.code} size={160} /></div>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}
