import { render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Link } from '../api'
import { loggedIn, mkLink, renderAt } from '../test/api-mock'
import { FlagBadge } from './FlagBadge'

afterEach(() => vi.unstubAllGlobals())

const link = (extra: Record<string, unknown> = {}) =>
  ({ domain_id: 1, domain: 'sho.rt', ...mkLink('abc', extra) }) as unknown as Link

const flagged = { flagged: true, flag_reason: 'URLhaus: malware_download' }

describe('FlagBadge', () => {
  it('renders nothing for a link that is not flagged', () => {
    const { container } = render(<FlagBadge link={link()} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('shows a danger badge with the reason in the tooltip and for screen readers', () => {
    render(<FlagBadge link={link(flagged)} />)
    const badge = screen.getByText('Flagged', { exact: false })
    expect(badge).toHaveClass('badge', 'danger')
    expect(badge).toHaveAttribute('title', 'Redirects disabled: URLhaus: malware_download')
    expect(badge).toHaveTextContent('Flagged (URLhaus: malware_download; redirects disabled)')
    expect(within(badge).getByText(/URLhaus: malware_download/)).toHaveClass('sr-only')
  })

  it('falls back to a generic reason', () => {
    render(<FlagBadge link={link({ flagged: true, flag_reason: null })} />)
    expect(screen.getByText('Flagged', { exact: false }))
      .toHaveAttribute('title', 'Redirects disabled: reported as malicious')
  })

  it('renders a server reason as text, never as markup', () => {
    const { container } = render(
      <FlagBadge link={link({ flagged: true, flag_reason: '<img src=x onerror=alert(1)>' })} />)
    expect(container.querySelector('img')).toBeNull()
    expect(container).toHaveTextContent('<img src=x onerror=alert(1)>')
  })
})

describe('flagged links in the app', () => {
  it('marks only the flagged row on the dashboard', async () => {
    loggedIn({
      'GET /api/v1/links': [200, { items: [mkLink('bad', flagged), mkLink('good')], total: 2 }],
    })
    renderAt('/app/dashboard')
    const badRow = (await screen.findByText('sho.rt/bad')).closest('tr')!
    const goodRow = screen.getByText('sho.rt/good').closest('tr')!
    expect(within(badRow).getByText('Flagged', { exact: false })).toHaveClass('badge', 'danger')
    expect(within(goodRow).queryByText('Flagged', { exact: false })).not.toBeInTheDocument()
  })

  it('shows the badge on the stats page', async () => {
    loggedIn({
      'GET /api/v1/links/abc': [200, mkLink('abc', flagged)],
      'GET /api/v1/links/abc/stats': [200, {
        code: 'abc', days: 7, total: 0, bots: 0,
        by_day: Array.from({ length: 7 }, (_, i) => ({ date: `2026-12-0${i + 1}`, count: 0 })),
        referrers: [], devices: [], browsers: [], os: [], sources: [],
      }],
    })
    renderAt('/app/links/abc')
    const badge = await screen.findByText('Flagged', { exact: false })
    expect(badge).toHaveAttribute('title', 'Redirects disabled: URLhaus: malware_download')
  })
})
