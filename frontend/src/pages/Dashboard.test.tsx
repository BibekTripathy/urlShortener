import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkLink, mockApi, renderAt } from '../test/api-mock'
import { PAGE_SIZE } from './Dashboard'

afterEach(() => vi.unstubAllGlobals())

const shortTexts = () =>
  within(screen.getByRole('region', { name: 'Links' })).getAllByRole('link')
    .filter((a) => a.classList.contains('short')).map((a) => a.textContent)

describe('dashboard', () => {
  it('shows stat cards from the loaded list', async () => {
    loggedIn({
      'GET /api/v1/links': [200, {
        items: [mkLink('aaa', { clicks: 3 }), mkLink('bbb', { clicks: 10 }), mkLink('ccc', { clicks: 4 })],
        total: 12,
      }],
    })
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/aaa')
    const summary = within(screen.getByRole('region', { name: 'Summary' }))
    const card = (label: string) => summary.getByText(label).closest('div')!
    expect(within(card('Links')).getByText('12')).toBeInTheDocument()
    expect(within(card('Clicks')).getByText('17')).toBeInTheDocument()
    expect(within(card('Clicks')).getByText(/on this page/)).toBeInTheDocument()
    expect(within(card('Top link')).getByText('bbb')).toBeInTheDocument()
    expect(within(card('Top link')).getByText('10 clicks, on this page')).toBeInTheDocument()
  })

  it('shows placeholders in the stat cards when there are no links', async () => {
    loggedIn({ 'GET /api/v1/links': [200, { items: [], total: 0 }] })
    renderAt('/app/dashboard')
    await screen.findByText(/No links yet/)
    const summary = within(screen.getByRole('region', { name: 'Summary' }))
    expect(within(summary.getByText('Links').closest('div')!).getByText('0')).toBeInTheDocument()
    expect(within(summary.getByText('Top link').closest('div')!).getByText('—')).toBeInTheDocument()
  })

  it('lists my links from the API', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links': [200, { items: [mkLink('aaa', { clicks: 3 }), mkLink('bbb')], total: 2 }],
    })
    renderAt('/app/dashboard')
    expect(await screen.findByText('sho.rt/aaa')).toBeInTheDocument()
    expect(screen.getByText('sho.rt/bbb')).toBeInTheDocument()
    const row = screen.getByText('sho.rt/aaa').closest('tr')!
    expect(within(row).getByRole('cell', { name: '3' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'My links (2)' })).toBeInTheDocument()
    expect(screen.queryByRole('navigation', { name: 'Pagination' })).not.toBeInTheDocument()
    const [[url, init]] = callsTo(fetchMock, 'GET /api/v1/links')
    expect(url).toBe(`/api/v1/links?limit=${PAGE_SIZE}&offset=0`)
    expect(init.credentials).toBe('include')
    expect(init.headers).not.toHaveProperty('X-Requested-With')
  })

  it('has an Export CSV download pointing at the export endpoint', async () => {
    loggedIn({ 'GET /api/v1/links': [200, { items: [mkLink('aaa')], total: 1 }] })
    renderAt('/app/dashboard')
    const link = await screen.findByRole('link', { name: 'Export CSV' })
    expect(link).toHaveAttribute('href', '/api/v1/links/export.csv')
    expect(link).toHaveAttribute('download', 'links.csv')
  })

  it('shows an empty state', async () => {
    loggedIn({ 'GET /api/v1/links': [200, { items: [], total: 0 }] })
    renderAt('/app/dashboard')
    expect(await screen.findByText(/No links yet/)).toBeInTheDocument()
  })

  it('paginates with limit/offset', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links': (url) => {
        const offset = Number(new URL(url, 'http://x').searchParams.get('offset'))
        const code = offset === 0 ? 'first' : offset === PAGE_SIZE ? 'second' : 'third'
        return [200, { items: [mkLink(code)], total: PAGE_SIZE * 2 + 5 }]
      },
    })
    renderAt('/app/dashboard')
    expect(await screen.findByText('sho.rt/first')).toBeInTheDocument()
    expect(screen.getByText('Page 1 of 3')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled()

    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('sho.rt/second')).toBeInTheDocument()
    expect(screen.getByText('Page 2 of 3')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('sho.rt/third')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()

    await userEvent.click(screen.getByRole('button', { name: 'Previous' }))
    expect(await screen.findByText('sho.rt/second')).toBeInTheDocument()
    expect(callsTo(fetchMock, 'GET /api/v1/links').map(([u]) => u)).toEqual([
      `/api/v1/links?limit=${PAGE_SIZE}&offset=0`,
      `/api/v1/links?limit=${PAGE_SIZE}&offset=${PAGE_SIZE}`,
      `/api/v1/links?limit=${PAGE_SIZE}&offset=${PAGE_SIZE * 2}`,
      `/api/v1/links?limit=${PAGE_SIZE}&offset=${PAGE_SIZE}`,
    ])
  })

  it('searches and sorts by clicks or date client-side', async () => {
    loggedIn({
      'GET /api/v1/links': [200, {
        items: [
          mkLink('newest', { clicks: 1, created_at: '2026-03-01T00:00:00Z', url: 'https://docs.example.com' }),
          mkLink('middle', { clicks: 9, created_at: '2026-02-01T00:00:00Z' }),
          mkLink('oldest', { clicks: 5, created_at: '2026-01-01T00:00:00Z', url: 'https://docs.other.org' }),
        ],
        total: 3,
      }],
    })
    renderAt('/app/dashboard')
    await screen.findByText('sho.rt/newest')
    expect(shortTexts()).toEqual(['sho.rt/newest', 'sho.rt/middle', 'sho.rt/oldest'])

    const sort = screen.getByLabelText('Sort by')
    await userEvent.selectOptions(sort, 'clicks-desc')
    expect(shortTexts()).toEqual(['sho.rt/middle', 'sho.rt/oldest', 'sho.rt/newest'])
    await userEvent.selectOptions(sort, 'clicks-asc')
    expect(shortTexts()).toEqual(['sho.rt/newest', 'sho.rt/oldest', 'sho.rt/middle'])
    await userEvent.selectOptions(sort, 'oldest')
    expect(shortTexts()).toEqual(['sho.rt/oldest', 'sho.rt/middle', 'sho.rt/newest'])

    await userEvent.type(screen.getByLabelText('Search links'), 'DOCS')
    expect(shortTexts()).toEqual(['sho.rt/oldest', 'sho.rt/newest'])
    await userEvent.clear(screen.getByLabelText('Search links'))
    await userEvent.type(screen.getByLabelText('Search links'), 'zzz')
    expect(screen.getByText(/No links match/)).toBeInTheDocument()
  })

  it('redirects to login when the links request returns 401', async () => {
    loggedIn({ 'GET /api/v1/links': [401, { detail: 'not authenticated' }] })
    renderAt('/app/dashboard')
    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(screen.getByText('Please log in to continue.')).toBeInTheDocument()
    expect(screen.queryByTestId('user-email')).not.toBeInTheDocument()
  })

  it('redirects anonymous visitors to login without loading links', async () => {
    const fetchMock = mockApi()
    renderAt('/app/dashboard')
    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    await waitFor(() => expect(callsTo(fetchMock, 'GET /api/v1/links')).toHaveLength(0))
  })
})
