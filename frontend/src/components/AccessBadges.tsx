import type { Link } from '../api'
import './AccessBadges.css'

const LOCK = (
  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <rect x="4" y="11" width="16" height="10" rx="2" />
    <path d="M8 11V7a4 4 0 0 1 8 0v4" />
  </svg>
)

/**
 * Access indicators for one of my links (M7 feature B, plus M8 D), shown in the dashboard row
 * and on the stats page:
 * - a lock when visitors must enter a password (the password itself is never returned);
 * - "3/5 uses" when the link has a click limit, in the danger colour once it is used up
 *   (from then on visitors get 410 Gone);
 * - "Disabled by moderator" when an admin took the link down after an abuse report. Owners
 *   cannot undo it, so the tooltip carries the moderator's reason and where to appeal.
 * Renders nothing for an ordinary link.
 */
export function AccessBadges({ link }: { link: Link }) {
  const max = link.max_clicks
  if (!link.has_password && max === null && !link.disabled) return null
  // `uses` can exceed max_clicks when the limit was lowered after visits (never reset):
  // show the real numbers, the link is simply used up.
  const usedUp = max !== null && link.uses >= max
  return (
    <>
      {link.disabled && (
        <span className="badge danger"
          title={`${link.disabled_reason ?? 'No reason given'}. Contact the operator to appeal.`}>
          Disabled by moderator
        </span>
      )}
      {link.has_password && (
        // role="img" + aria-label: an icon-only badge still has a name for screen readers;
        // title gives sighted users the same words on hover.
        <span className="badge muted lock" role="img" aria-label="Password protected"
          title="Password protected">
          {LOCK}
        </span>
      )}
      {max !== null && (
        <span className={`badge ${usedUp ? 'danger' : 'muted'}`}
          title={`Max clicks: ${link.uses.toLocaleString()} of ${max.toLocaleString()} used`}>
          {link.uses.toLocaleString()}/{max.toLocaleString()} uses{usedUp && ' — used up'}
        </span>
      )}
    </>
  )
}
