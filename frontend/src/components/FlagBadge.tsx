import type { Link } from '../api'

/**
 * "Flagged" badge for a link whose target is on a threat feed (M7 feature A). The server
 * already refuses to redirect it (visitors get a "link disabled" page); the badge tells
 * the owner that, and why.
 *
 * The visible part stays one short word so it fits in a crowded table row. The reason
 * (e.g. "URLhaus: malware_download") is in the tooltip for mouse users and in visually
 * hidden text for screen readers, so "Flagged" is never announced without the why.
 * The reason comes from the server and is rendered as text (React escapes it).
 */
export function FlagBadge({ link }: { link: Link }) {
  if (!link.flagged) return null
  const reason = link.flag_reason ?? 'reported as malicious'
  return (
    <span className="badge danger" title={`Redirects disabled: ${reason}`}>
      Flagged<span className="sr-only"> ({reason}; redirects disabled)</span>
    </span>
  )
}
