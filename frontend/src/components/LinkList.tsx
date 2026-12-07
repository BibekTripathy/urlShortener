import { Fragment, useState } from 'react'
import { Link as RouterLink } from 'react-router'
import type { Link } from '../api'
import { linkKey, statsPath } from '../links'
import { AccessBadges } from './AccessBadges'
import { CopyButton } from './CopyButton'
import { FlagBadge } from './FlagBadge'
import { LinkActions } from './LinkActions'
import { QrCode } from './QrCode'

const fmtDate = (iso: string) => {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString()
}

export function LinkList({
  links, title, onUpdated, onDeleted,
}: {
  links: Link[]; title: string
  onUpdated: (l: Link) => void; onDeleted: (l: Link) => void
}) {
  const [qrOpen, setQrOpen] = useState<string | null>(null)
  if (links.length === 0) return null
  return (
    <section aria-label={title}>
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th scope="col">Short link</th>
              <th scope="col">Destination</th>
              <th scope="col" className="num">Clicks</th>
              <th scope="col" className="col-created">Created</th>
              <th scope="col"><span className="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {links.map((l) => (
              <Fragment key={linkKey(l)}>
                <tr>
                  <td>
                    <div className="short-cell">
                      <a href={l.short_url} target="_blank" rel="noreferrer" className="short">
                        {l.short_url.replace(/^https?:\/\//, '')}
                      </a>
                      <CopyButton text={l.short_url} />
                      <FlagBadge link={l} />
                      <AccessBadges link={l} />
                    </div>
                  </td>
                  <td className="dest"><span className="long" title={l.url}>{l.url}</span></td>
                  <td className="num clicks-cell" title="Clicks">{l.clicks}</td>
                  <td className="nowrap col-created"><time dateTime={l.created_at}>{fmtDate(l.created_at)}</time></td>
                  <td className="actions-cell">
                    <div className="row-actions">
                      <RouterLink to={statsPath(l)} className="stats-link"
                        aria-label={`Stats for ${l.code}`}>Stats</RouterLink>
                      <LinkActions link={l} onUpdated={onUpdated} onDeleted={() => onDeleted(l)}
                        onQr={() => setQrOpen((c) => (c === linkKey(l) ? null : linkKey(l)))} />
                    </div>
                  </td>
                </tr>
                {qrOpen === linkKey(l) && (
                  <tr className="qr-row">
                    <td colSpan={5}><QrCode code={l.code} domainId={l.domain_id} size={160} /></td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}
