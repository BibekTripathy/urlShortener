import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkLink, renderAt } from '../test/api-mock'

const svg = new Blob(['<svg xmlns="http://www.w3.org/2000/svg"></svg>'], { type: 'image/svg+xml' })
const png = new Blob([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], { type: 'image/png' })
const qrRoute = (url: string): [number, unknown] =>
  [200, new URL(url, 'http://x').searchParams.get('format') === 'png' ? png : svg]

const emptyStats = (n = 7) => ({
  code: 'abc', days: n, total: 0, bots: 0,
  by_day: Array.from({ length: n }, (_, i) => ({ date: `2026-11-${String(20 + i).padStart(2, '0')}`, count: 0 })),
  referrers: [], devices: [], browsers: [], os: [], sources: [],
})

let created: Blob[]
let clicked: { href: string; download: string }[]

beforeEach(() => {
  created = []
  clicked = []
  // jsdom has no object URLs; stub a subclass so the real URL global stays untouched.
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn((b: Blob) => { created.push(b); return `blob:mock/${created.length}` })
    static revokeObjectURL = vi.fn()
  })
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    clicked.push({ href: this.href, download: this.download })
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('QR on the stats page', () => {
  it('shows a preview and downloads SVG and PNG', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links/abc': [200, mkLink('abc')],
      'GET /api/v1/links/abc/stats': [200, emptyStats()],
      'GET /api/v1/links/abc/qr': qrRoute,
    })
    renderAt('/app/links/abc')
    const region = within(await screen.findByRole('region', { name: 'QR code' }))
    const img = await region.findByRole('img', { name: 'QR code for abc' })
    expect(img).toHaveAttribute('src', 'blob:mock/1')

    const [[url, init]] = callsTo(fetchMock, 'GET /api/v1/links/abc/qr')
    expect(url).toBe('/api/v1/links/abc/qr?format=svg&size=192')
    expect(init.credentials).toBe('include')

    await userEvent.click(region.getByRole('button', { name: 'Download PNG' }))
    await waitFor(() => expect(clicked).toHaveLength(1))
    expect(clicked[0].download).toBe('qr-abc.png')
    expect(created.at(-1)).toBe(png)

    await userEvent.click(region.getByRole('button', { name: 'Download SVG' }))
    await waitFor(() => expect(clicked).toHaveLength(2))
    expect(clicked[1].download).toBe('qr-abc.svg')

    const urls = callsTo(fetchMock, 'GET /api/v1/links/abc/qr').map(([u]) => u)
    expect(urls).toEqual([
      '/api/v1/links/abc/qr?format=svg&size=192',
      '/api/v1/links/abc/qr?format=png&size=1024',
      '/api/v1/links/abc/qr?format=svg&size=1024',
    ])
  })

  it('shows an error when the QR request fails', async () => {
    loggedIn({
      'GET /api/v1/links/abc': [200, mkLink('abc')],
      'GET /api/v1/links/abc/stats': [200, emptyStats()],
      'GET /api/v1/links/abc/qr': [500, { detail: 'boom' }],
    })
    renderAt('/app/links/abc')
    const region = within(await screen.findByRole('region', { name: 'QR code' }))
    expect(await region.findByRole('alert')).toHaveTextContent('boom')
    expect(region.queryByRole('img')).toBeNull()
  })
})

describe('QR on the dashboard', () => {
  it('toggles a QR panel per row with download buttons', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links': [200, { items: [mkLink('abc'), mkLink('xyz')], total: 2 }],
      'GET /api/v1/links/xyz/qr': qrRoute,
    })
    renderAt('/app/dashboard')
    const more = await screen.findByRole('button', { name: 'More actions for xyz' })
    const toggle = async () => {
      await userEvent.click(more)
      await userEvent.click(screen.getByRole('menuitem', { name: 'QR code for xyz' }))
    }
    expect(screen.queryByRole('group', { name: 'QR code for xyz' })).toBeNull()
    expect(callsTo(fetchMock, 'GET /api/v1/links/xyz/qr')).toHaveLength(0)

    await toggle()
    const panel = within(screen.getByRole('group', { name: 'QR code for xyz' }))
    expect(await panel.findByRole('img', { name: 'QR code for xyz' })).toBeInTheDocument()
    expect(panel.getByRole('button', { name: 'Download SVG' })).toBeInTheDocument()

    await userEvent.click(panel.getByRole('button', { name: 'Download PNG' }))
    await waitFor(() => expect(clicked).toEqual([expect.objectContaining({ download: 'qr-xyz.png' })]))
    expect(callsTo(fetchMock, 'GET /api/v1/links/abc/qr')).toHaveLength(0)

    await toggle()
    expect(screen.queryByRole('group', { name: 'QR code for xyz' })).toBeNull()
  })
})
