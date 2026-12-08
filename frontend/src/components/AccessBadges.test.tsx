import { render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Link } from '../api'
import { loggedIn, mkLink, renderAt } from '../test/api-mock'
import { AccessBadges } from './AccessBadges'

afterEach(() => vi.unstubAllGlobals())

const link = (extra: Partial<Link> = {}) => mkLink('abc', extra) as Link

describe('AccessBadges', () => {
  it('renders nothing for an ordinary link', () => {
    const { container } = render(<AccessBadges link={link()} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('shows an accessible lock for a password-protected link', () => {
    render(<AccessBadges link={link({ has_password: true })} />)
    const lock = screen.getByRole('img', { name: 'Password protected' })
    expect(lock).toHaveAttribute('title', 'Password protected')
    expect(screen.queryByText(/uses/)).not.toBeInTheDocument()
  })

  it('shows uses against the limit as a muted badge', () => {
    render(<AccessBadges link={link({ max_clicks: 5, uses: 3 })} />)
    const badge = screen.getByText('3/5 uses')
    expect(badge).toHaveClass('badge', 'muted')
    expect(badge).not.toHaveClass('danger')
    expect(screen.queryByRole('img', { name: 'Password protected' })).not.toBeInTheDocument()
  })

  it('turns red once the link is used up', () => {
    render(<AccessBadges link={link({ max_clicks: 5, uses: 5 })} />)
    expect(screen.getByText('5/5 uses — used up')).toHaveClass('badge', 'danger')
  })

  it('shows the real count when the limit was lowered below the uses', () => {
    render(<AccessBadges link={link({ max_clicks: 2, uses: 3 })} />)
    expect(screen.getByText('3/2 uses — used up')).toHaveClass('danger')
  })

  it('shows both for a password-protected one-time link', () => {
    render(<AccessBadges link={link({ has_password: true, max_clicks: 1, uses: 0 })} />)
    expect(screen.getByRole('img', { name: 'Password protected' })).toBeInTheDocument()
    expect(screen.getByText('0/1 uses')).toHaveClass('muted')
  })

  it('shows "Disabled by moderator" with the reason on hover', () => {
    render(<AccessBadges link={link({ disabled: true, disabled_reason: 'phishing' })} />)
    const badge = screen.getByText('Disabled by moderator')
    expect(badge).toHaveClass('badge', 'danger')
    expect(badge).toHaveAttribute('title', expect.stringContaining('phishing'))
  })

  it('shows the moderator badge even for an otherwise ordinary link', () => {
    const { container } = render(<AccessBadges link={link({ disabled: true })} />)
    expect(container).not.toBeEmptyDOMElement()
  })

  it('appears in the dashboard rows', async () => {
    loggedIn({
      'GET /api/v1/links': [200, {
        items: [mkLink('aaa', { has_password: true }), mkLink('bbb', { max_clicks: 10, uses: 4 }), mkLink('ccc')],
        total: 3,
      }],
    })
    renderAt('/app/dashboard')
    const rowOf = async (code: string) => (await screen.findByText(`sho.rt/${code}`)).closest('tr') as HTMLElement
    expect(within(await rowOf('aaa')).getByRole('img', { name: 'Password protected' })).toBeInTheDocument()
    expect(within(await rowOf('bbb')).getByText('4/10 uses')).toBeInTheDocument()
    const plain = await rowOf('ccc')
    expect(within(plain).queryByRole('img', { name: 'Password protected' })).not.toBeInTheDocument()
    expect(within(plain).queryByText(/uses/)).not.toBeInTheDocument()
  })
})
