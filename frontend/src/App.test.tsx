import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkLink, mockApi, renderAt } from './test/api-mock'

const emptyLinks = { 'GET /api/v1/links': [200, { items: [], total: 0 }] as [number, unknown] }

const link = mkLink('abc1234', { url: 'https://example.com/long' })

afterEach(() => vi.unstubAllGlobals())

describe('create bar (logged in)', () => {
  it('renders the form with submit disabled until a URL is typed', async () => {
    loggedIn(emptyLinks)
    renderAt('/app/dashboard')
    const btn = await screen.findByRole('button', { name: 'Create' })
    expect(btn).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Long URL'), 'https://example.com')
    expect(btn).toBeEnabled()
  })

  it('creates a link with cookies + CSRF header and lists it', async () => {
    const fetchMock = loggedIn({ ...emptyLinks, 'POST /api/v1/links': [201, link] })
    renderAt('/app/dashboard')
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com/long')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByText('sho.rt/abc1234')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Created sho.rt/abc1234.')
    expect(screen.getByLabelText('Long URL')).toHaveValue('')
    const [[url, init]] = callsTo(fetchMock, 'POST /api/v1/links')
    expect(url).toBe('/api/v1/links')
    expect(init.credentials).toBe('include')
    expect(init.headers).toMatchObject({ 'X-Requested-With': 'XMLHttpRequest' })
    expect(JSON.parse(init.body as string)).toEqual({ url: 'https://example.com/long' })
    expect(localStorage.length).toBe(0) // no more local "recent" list
  })

  it('sends alias and expiry options', async () => {
    const fetchMock = loggedIn({ ...emptyLinks, 'POST /api/v1/links': [201, mkLink('mine')] })
    renderAt('/app/dashboard')
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com')
    await userEvent.click(screen.getByRole('button', { name: 'More options' }))
    await userEvent.type(screen.getByLabelText('Custom alias'), 'mine')
    await userEvent.type(screen.getByLabelText('Expires in (days)'), '7')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(1))
    expect(JSON.parse(callsTo(fetchMock, 'POST /api/v1/links')[0][1].body as string)).toEqual({
      url: 'https://example.com', alias: 'mine', expires_in_days: 7,
    })
  })

  it('shows API error messages', async () => {
    loggedIn({ ...emptyLinks, 'POST /api/v1/links': [409, { detail: 'alias already taken' }] })
    renderAt('/app/dashboard')
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('alias already taken')
  })

  it('formats validation errors', async () => {
    loggedIn({ ...emptyLinks, 'POST /api/v1/links': [422, { detail: [{ msg: 'Value error, alias is reserved' }] }] })
    renderAt('/app/dashboard')
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('alias is reserved')
  })

  it('redirects to login when creating a link returns 401 (session expired)', async () => {
    loggedIn({ ...emptyLinks, 'POST /api/v1/links': [401, { detail: 'not authenticated' }] })
    renderAt('/app/dashboard')
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.getByText('Please log in to continue.')).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: 'Account' }) // header is logged out
    expect(within(nav).getByRole('link', { name: 'Register' })).toBeInTheDocument()
  })
})

describe('landing (logged out)', () => {
  it('shows a landing page with Log in / Create account links and no sidebar', async () => {
    const fetchMock = mockApi()
    renderAt()
    const hero = await screen.findByRole('region', { name: 'Welcome' })
    expect(within(hero).getByRole('heading', { level: 1 })).toBeInTheDocument()
    expect(within(hero).getByText(/Log in to shorten links/)).toBeInTheDocument()
    expect(within(hero).getByRole('link', { name: 'Log in' })).toHaveAttribute('href', '/app/login')
    expect(within(hero).getByRole('link', { name: 'Create account' })).toHaveAttribute('href', '/app/register')
    expect(screen.queryByLabelText('Long URL')).not.toBeInTheDocument()
    expect(screen.queryByRole('navigation', { name: 'Main' })).not.toBeInTheDocument()
    expect(callsTo(fetchMock, 'GET /api/v1/auth/me')[0][1].credentials).toBe('include')
  })
})

describe('routing', () => {
  it('redirects / to the dashboard when logged in', async () => {
    loggedIn(emptyLinks)
    renderAt('/')
    expect(await screen.findByRole('heading', { name: 'Links', level: 1 })).toBeInTheDocument()
    expect(screen.getByLabelText('Long URL')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Welcome' })).not.toBeInTheDocument()
  })

  it('redirects /app to the dashboard', async () => {
    loggedIn(emptyLinks)
    renderAt('/app')
    expect(await screen.findByLabelText('Long URL')).toBeInTheDocument()
    expect(screen.queryByText('Page not found')).not.toBeInTheDocument()
  })

  it('shows NotFound with a link home for unknown /app/* paths', async () => {
    loggedIn(emptyLinks)
    renderAt('/app/does-not-exist')
    expect(screen.getByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
    expect(screen.queryByLabelText('Long URL')).not.toBeInTheDocument()
    const home = screen.getByRole('link', { name: 'Back home' })
    expect(home).toHaveAttribute('href', '/')
    await userEvent.click(home)
    expect(await screen.findByLabelText('Long URL')).toBeInTheDocument()
  })
})

describe('sidebar shell', () => {
  it('lists Links, Bulk, Domains and Settings and marks the current route', async () => {
    loggedIn(emptyLinks)
    renderAt('/app/dashboard')
    const nav = await screen.findByRole('navigation', { name: 'Main' })
    const links = within(nav).getAllByRole('link')
    expect(links.map((a) => a.textContent)).toEqual(['Links', 'Bulk', 'Domains', 'Settings'])
    expect(links.map((a) => a.getAttribute('href'))).toEqual(['/app/dashboard', '/app/bulk', '/app/domains', '/app/settings'])
    expect(within(nav).getByRole('link', { name: 'Links' })).toHaveAttribute('aria-current', 'page')
    expect(within(nav).getByRole('link', { name: 'Bulk' })).not.toHaveAttribute('aria-current')
    expect(screen.getByTestId('user-email')).toHaveTextContent('me@example.com')
  })

  it('moves the active state when navigating', async () => {
    loggedIn({ ...emptyLinks, 'GET /api/v1/domains': [200, { primary: { id: 1, hostname: 'sho.rt', verified: true }, items: [] }] })
    renderAt('/app/dashboard')
    const nav = await screen.findByRole('navigation', { name: 'Main' })
    await userEvent.click(within(nav).getByRole('link', { name: 'Domains' }))
    expect(await screen.findByRole('heading', { name: 'Custom domains' })).toBeInTheDocument()
    expect(within(nav).getByRole('link', { name: 'Domains' })).toHaveAttribute('aria-current', 'page')
    expect(within(nav).getByRole('link', { name: 'Links' })).not.toHaveAttribute('aria-current')
  })

  it('keeps Links active on a link stats page', async () => {
    loggedIn({ 'GET /api/v1/links/abc': [200, link], 'GET /api/v1/links/abc/stats': [404, { detail: 'nope' }] })
    renderAt('/app/links/abc')
    const nav = await screen.findByRole('navigation', { name: 'Main' })
    expect(within(nav).getByRole('link', { name: 'Links' })).toHaveAttribute('aria-current', 'page')
  })

  it('toggles the mobile menu', async () => {
    loggedIn(emptyLinks)
    renderAt('/app/dashboard')
    const btn = await screen.findByRole('button', { name: 'Menu' })
    expect(btn).toHaveAttribute('aria-expanded', 'false')
    expect(btn).toHaveAttribute('aria-controls', 'sidebar')
    expect(document.getElementById('sidebar')).not.toHaveClass('open')
    await userEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'true')
    expect(document.getElementById('sidebar')).toHaveClass('open')
    await userEvent.click(btn)
    expect(btn).toHaveAttribute('aria-expanded', 'false')
  })

  it('closes the mobile menu after choosing a page', async () => {
    loggedIn({ ...emptyLinks, 'GET /api/v1/domains': [200, { primary: { id: 1, hostname: 'sho.rt', verified: true }, items: [] }] })
    renderAt('/app/dashboard')
    const btn = await screen.findByRole('button', { name: 'Menu' })
    await userEvent.click(btn)
    await userEvent.click(within(screen.getByRole('navigation', { name: 'Main' })).getByRole('link', { name: 'Domains' }))
    expect(btn).toHaveAttribute('aria-expanded', 'false')
  })
})

describe('privacy notices', () => {
  it('landing shows the privacy line linking to /app/privacy', async () => {
    mockApi()
    renderAt()
    const hero = await screen.findByRole('region', { name: 'Welcome' })
    expect(within(hero).getByText(/Clicks are counted without IP addresses or cookies/)).toBeInTheDocument()
    expect(within(hero).getByRole('link', { name: 'What we collect' })).toHaveAttribute('href', '/app/privacy')
  })
})
