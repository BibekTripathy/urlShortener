import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkLink, mockApi, renderAt } from './test/api-mock'

const link = mkLink('abc1234', { url: 'https://example.com/long' })

afterEach(() => vi.unstubAllGlobals())

describe('Home (logged in)', () => {
  it('renders the form with submit disabled until a URL is typed', async () => {
    loggedIn()
    renderAt()
    const btn = await screen.findByRole('button', { name: 'Shorten' })
    expect(btn).toBeDisabled()
    await userEvent.type(screen.getByLabelText('Long URL'), 'https://example.com')
    expect(btn).toBeEnabled()
  })

  it('creates a link with cookies + CSRF header and lists it', async () => {
    const fetchMock = loggedIn({ 'POST /api/v1/links': [201, link] })
    renderAt()
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com/long')
    await userEvent.click(screen.getByRole('button', { name: 'Shorten' }))
    expect(await screen.findByText('sho.rt/abc1234')).toBeInTheDocument()
    const [[url, init]] = callsTo(fetchMock, 'POST /api/v1/links')
    expect(url).toBe('/api/v1/links')
    expect(init.credentials).toBe('include')
    expect(init.headers).toMatchObject({ 'X-Requested-With': 'XMLHttpRequest' })
    expect(JSON.parse(init.body as string)).toEqual({ url: 'https://example.com/long' })
    expect(localStorage.length).toBe(0) // no more local "recent" list
  })

  it('sends alias and expiry options', async () => {
    const fetchMock = loggedIn({ 'POST /api/v1/links': [201, mkLink('mine')] })
    renderAt()
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com')
    await userEvent.click(screen.getByRole('button', { name: '+ Options' }))
    await userEvent.type(screen.getByLabelText('Custom alias'), 'mine')
    await userEvent.type(screen.getByLabelText('Expires in (days)'), '7')
    await userEvent.click(screen.getByRole('button', { name: 'Shorten' }))
    await waitFor(() => expect(callsTo(fetchMock, 'POST /api/v1/links')).toHaveLength(1))
    expect(JSON.parse(callsTo(fetchMock, 'POST /api/v1/links')[0][1].body as string)).toEqual({
      url: 'https://example.com', alias: 'mine', expires_in_days: 7,
    })
  })

  it('shows API error messages', async () => {
    loggedIn({ 'POST /api/v1/links': [409, { detail: 'alias already taken' }] })
    renderAt()
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Shorten' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('alias already taken')
  })

  it('formats validation errors', async () => {
    loggedIn({ 'POST /api/v1/links': [422, { detail: [{ msg: 'Value error, alias is reserved' }] }] })
    renderAt()
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Shorten' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('alias is reserved')
  })

  it('redirects to login when creating a link returns 401 (session expired)', async () => {
    loggedIn({ 'POST /api/v1/links': [401, { detail: 'not authenticated' }] })
    renderAt()
    await userEvent.type(await screen.findByLabelText('Long URL'), 'https://example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Shorten' }))
    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.getByText('Please log in to continue.')).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: 'Account' }) // header is logged out
    expect(within(nav).getByRole('link', { name: 'Register' })).toBeInTheDocument()
  })
})

describe('Home (logged out)', () => {
  it('shows a login prompt instead of the shorten form', async () => {
    const fetchMock = mockApi()
    renderAt()
    expect(await screen.findByText(/Log in to shorten links/)).toBeInTheDocument()
    expect(screen.queryByLabelText('Long URL')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Create account' })).toHaveAttribute('href', '/app/register')
    expect(callsTo(fetchMock, 'GET /api/v1/auth/me')[0][1].credentials).toBe('include')
  })
})

describe('routing', () => {
  it('redirects /app to home', async () => {
    loggedIn()
    renderAt('/app')
    expect(await screen.findByLabelText('Long URL')).toBeInTheDocument()
    expect(screen.queryByText('Page not found')).not.toBeInTheDocument()
  })

  it('shows NotFound with a link home for unknown /app/* paths', async () => {
    loggedIn()
    renderAt('/app/does-not-exist')
    expect(screen.getByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
    expect(screen.queryByLabelText('Long URL')).not.toBeInTheDocument()
    const home = screen.getByRole('link', { name: 'Back home' })
    expect(home).toHaveAttribute('href', '/')
    await userEvent.click(home)
    expect(await screen.findByLabelText('Long URL')).toBeInTheDocument()
  })
})
