import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkLink, mockApi, renderAt } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const days = (n: number, counts: Record<number, number> = {}) =>
  Array.from({ length: n }, (_, i) => ({
    date: new Date(Date.UTC(2026, 11, 2) - (n - 1 - i) * 86400000).toISOString().slice(0, 10),
    count: counts[i] ?? 0,
  }))

const mkStats = (n: number, extra: Record<string, unknown> = {}) => ({
  code: 'abc', days: n, total: 0, bots: 0, by_day: days(n),
  referrers: [], devices: [], browsers: [], os: [], sources: [], ...extra,
})

const statsRoute = (url: string): [number, unknown] => {
  const n = Number(new URL(url, 'http://x').searchParams.get('days'))
  return n === 30
    ? [200, mkStats(30, { total: 12, by_day: days(30, { 0: 5, 29: 7 }), devices: [{ name: 'mobile', count: 12 }] })]
    : [200, mkStats(n, {
        total: 4, bots: 2, by_day: days(n, { 6: 3, 5: 1 }),
        referrers: [{ name: 't.co', count: 3 }, { name: 'direct', count: 1 }],
        devices: [{ name: 'desktop', count: 4 }],
        browsers: [{ name: 'Firefox', count: 4 }],
        os: [{ name: 'Linux', count: 4 }],
        sources: [{ name: 'qr', count: 2 }],
      })]
}

describe('link stats page', () => {
  it('renders totals, the chart and breakdowns', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links/abc': [200, mkLink('abc', { clicks: 9 })],
      'GET /api/v1/links/abc/stats': statsRoute,
    })
    renderAt('/app/links/abc')
    expect(await screen.findByTestId('stats-total')).toHaveTextContent('4')
    expect(screen.getByText(/in the last 7 days/)).toBeInTheDocument()
    expect(screen.getByText(/2 bot visits not counted/)).toBeInTheDocument()
    expect(await screen.findByText('9 clicks all time')).toBeInTheDocument()
    expect(screen.getByText('sho.rt/abc')).toBeInTheDocument()

    const chart = screen.getByRole('img', { name: /Clicks per day/ })
    expect(chart.tagName.toLowerCase()).toBe('svg')
    expect(chart.querySelector('polyline')).not.toBeNull()
    expect(screen.getAllByTestId('chart-point')).toHaveLength(7)
    expect(chart).toHaveAccessibleName(/2026-11-26 to 2026-12-02: 4 total, peak 3/)

    const refs = within(screen.getByRole('region', { name: 'Referrers' }))
    expect(refs.getByText('t.co')).toBeInTheDocument()
    expect(refs.getByText('3')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Sources' })).getByText('qr')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Browsers' })).getByText('Firefox')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'OS' })).getByText('Linux')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '7 days' })).toHaveAttribute('aria-pressed', 'true')

    const [[url, init]] = callsTo(fetchMock, 'GET /api/v1/links/abc/stats')
    expect(url).toBe('/api/v1/links/abc/stats?days=7')
    expect(init.credentials).toBe('include')
  })

  it('switches the range', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links/abc': [200, mkLink('abc')],
      'GET /api/v1/links/abc/stats': statsRoute,
    })
    renderAt('/app/links/abc')
    expect(await screen.findByTestId('stats-total')).toHaveTextContent('4')

    await userEvent.click(screen.getByRole('button', { name: '30 days' }))
    expect(await screen.findByText(/in the last 30 days/)).toBeInTheDocument()
    expect(screen.getByTestId('stats-total')).toHaveTextContent('12')
    expect(screen.getAllByTestId('chart-point')).toHaveLength(30)
    expect(screen.getByRole('button', { name: '30 days' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: '7 days' })).toHaveAttribute('aria-pressed', 'false')
    expect(within(screen.getByRole('region', { name: 'Referrers' })).getByText('No data')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '90 days' }))
    expect(await screen.findByText(/in the last 90 days/)).toBeInTheDocument()
    expect(callsTo(fetchMock, 'GET /api/v1/links/abc/stats').map(([u]) => u)).toEqual([
      '/api/v1/links/abc/stats?days=7',
      '/api/v1/links/abc/stats?days=30',
      '/api/v1/links/abc/stats?days=90',
    ])
  })

  it('reads the range from the URL', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links/abc': [200, mkLink('abc')],
      'GET /api/v1/links/abc/stats': statsRoute,
    })
    renderAt('/app/links/abc?days=30')
    expect(await screen.findByText(/in the last 30 days/)).toBeInTheDocument()
    expect(callsTo(fetchMock, 'GET /api/v1/links/abc/stats')[0][0]).toBe('/api/v1/links/abc/stats?days=30')
  })

  it('shows not found for a link that is not mine', async () => {
    loggedIn({
      'GET /api/v1/links/zzz': [404, { detail: 'link not found' }],
      'GET /api/v1/links/zzz/stats': [404, { detail: 'link not found' }],
    })
    renderAt('/app/links/zzz')
    expect(await screen.findByRole('alert')).toHaveTextContent('Link not found.')
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
  })

  it('redirects anonymous visitors to login', async () => {
    const fetchMock = mockApi()
    renderAt('/app/links/abc')
    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
    expect(callsTo(fetchMock, 'GET /api/v1/links/abc/stats')).toHaveLength(0)
  })

  it('is linked from dashboard rows', async () => {
    loggedIn({
      'GET /api/v1/links': [200, { items: [mkLink('abc')], total: 1 }],
      'GET /api/v1/links/abc': [200, mkLink('abc')],
      'GET /api/v1/links/abc/stats': statsRoute,
    })
    renderAt('/app/dashboard')
    await userEvent.click(await screen.findByRole('link', { name: 'Stats for abc' }))
    expect(await screen.findByTestId('stats-total')).toHaveTextContent('4')
  })
})

describe('link stats privacy note', () => {
  it('says what the stats are built from', async () => {
    loggedIn({
      'GET /api/v1/links/abc': [200, mkLink('abc')],
      'GET /api/v1/links/abc/stats': statsRoute,
    })
    renderAt('/app/links/abc')
    await screen.findByTestId('stats-total')
    expect(screen.getByText(/Built from each click's time, referring site \(domain only\)/)).toBeInTheDocument()
    expect(screen.getByText(/No IP addresses or cookies\./)).toBeInTheDocument()
    expect(screen.getByText(/2 bot visits not counted/)).toBeInTheDocument()
  })
})
