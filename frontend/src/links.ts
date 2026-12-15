import type { Link } from './api'

/** Rows are identified by domain + code: the same code can exist on two of my domains. */
export const linkKey = (l: Link) => `${l.domain_id}:${l.code}`

/** Stats page route; `?domain_id=` picks the right link when a code is on several domains. */
export const statsPath = (l: Link) =>
  `/app/links/${encodeURIComponent(l.code)}${l.domain_id ? `?domain_id=${l.domain_id}` : ''}`

/** A URL without its scheme, for display. */
export const shortHost = (url: string) => url.replace(/^https?:\/\//, '')
