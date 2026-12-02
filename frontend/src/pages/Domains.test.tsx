import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkLink, renderAt } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const mkDomain = (id: number, hostname: string, verified = false) => ({
  id, hostname, verified, verified_at: verified ? '2026-01-02T00:00:00Z' : null,
  created_at: '2026-01-01T00:00:00Z',
  txt_name: `_shrt-verify.${hostname}`, txt_value: `shrt-token-${id}`, cname_target: 'sho.rt',
})

const domainList = (...items: ReturnType<typeof mkDomain>[]) =>
  [200, { primary: { id: 1, hostname: 'sho.rt' }, items }] as [number, unknown]

// jsdom has no object URLs (QR previews); stub a subclass so the real URL global stays untouched.
const stubObjectUrls = () => vi.stubGlobal('URL', class extends URL {
  static createObjectURL = vi.fn(() => 'blob:mock/qr')
  static revokeObjectURL = vi.fn()
})

/** The row heading (an unverified host also appears in its CNAME record). */
const host = (hostname: string) => screen.findByText(hostname, { selector: 'strong' })
const item = (hostname: string) => screen.getByRole('listitem', { name: hostname })

describe('domains page', () => {
  it('is linked from the header and lists domains with DNS instructions', async () => {
    loggedIn({
      'GET /api/v1/domains': domainList(mkDomain(2, 'go.example.com'), mkDomain(3, 'l.acme.io', true)),
    })
    const user = userEvent.setup()
    renderAt('/app/domains')
    expect(await screen.findByRole('link', { name: 'Domains' })).toHaveAttribute('href', '/app/domains')

    await host('go.example.com')
    const unverified = item('go.example.com')
    expect(within(unverified).getByText('Not verified')).toBeInTheDocument()
    const table = within(unverified).getByRole('table', { name: 'DNS records for go.example.com' })
    expect(within(table).getByText('_shrt-verify.go.example.com')).toBeInTheDocument()
    expect(within(table).getByText('shrt-token-2')).toBeInTheDocument()
    expect(within(table).getByText('CNAME')).toBeInTheDocument()
    expect(within(table).getByText('sho.rt')).toBeInTheDocument()

    // copy buttons copy the exact record values
    await user.click(within(table).getByRole('button', { name: 'Copy shrt-token-2' }))
    expect(await navigator.clipboard.readText()).toBe('shrt-token-2')
    await user.click(within(table).getByRole('button', { name: 'Copy _shrt-verify.go.example.com' }))
    expect(await navigator.clipboard.readText()).toBe('_shrt-verify.go.example.com')

    const verified = item('l.acme.io')
    expect(within(verified).getByText('Verified')).toBeInTheDocument()
    expect(within(verified).queryByRole('table')).not.toBeInTheDocument()
    expect(within(verified).queryByRole('button', { name: /Verify/ })).not.toBeInTheDocument()
  })

  it('redirects to login when logged out', async () => {
    loggedIn({ 'GET /api/v1/auth/me': [401, { detail: 'not authenticated' }] })
    renderAt('/app/domains')
    expect(await screen.findByRole('heading', { name: 'Log in' })).toBeInTheDocument()
  })

  it('adds a domain', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/domains': domainList(),
      'POST /api/v1/domains': (_url, init) =>
        [201, mkDomain(7, JSON.parse(init.body as string).hostname)],
    })
    renderAt('/app/domains')
    await screen.findByText('No custom domains yet.')
    await userEvent.type(screen.getByLabelText('Hostname'), ' go.example.com ')
    await userEvent.click(screen.getByRole('button', { name: 'Add domain' }))

    expect(await host('go.example.com')).toBeInTheDocument()
    expect(within(item('go.example.com')).getByText('shrt-token-7')).toBeInTheDocument()
    expect(screen.getByLabelText('Hostname')).toHaveValue('')
    const [[, init]] = callsTo(fetchMock, 'POST /api/v1/domains')
    expect(JSON.parse(init.body as string)).toEqual({ hostname: 'go.example.com' })
    expect((init.headers as Record<string, string>)['X-Requested-With']).toBe('XMLHttpRequest')
  })

  it('shows the error when adding fails', async () => {
    loggedIn({
      'GET /api/v1/domains': domainList(),
      'POST /api/v1/domains': [409, { detail: 'domain already registered' }],
    })
    renderAt('/app/domains')
    await screen.findByText('No custom domains yet.')
    await userEvent.type(screen.getByLabelText('Hostname'), 'taken.example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Add domain' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('domain already registered')
  })

  it('verify success marks the domain verified and hides the DNS records', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/domains': domainList(mkDomain(2, 'go.example.com')),
      'POST /api/v1/domains/2/verify': [200, mkDomain(2, 'go.example.com', true)],
    })
    renderAt('/app/domains')
    await host('go.example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Verify go.example.com' }))
    expect(await within(item('go.example.com')).findByText('Verified')).toBeInTheDocument()
    expect(within(item('go.example.com')).queryByRole('table')).not.toBeInTheDocument()
    expect(callsTo(fetchMock, 'POST /api/v1/domains/2/verify')).toHaveLength(1)
  })

  it('verify failure shows the server message', async () => {
    loggedIn({
      'GET /api/v1/domains': domainList(mkDomain(2, 'go.example.com')),
      'POST /api/v1/domains/2/verify': [422, { detail: 'TXT record _shrt-verify.go.example.com not found' }],
    })
    renderAt('/app/domains')
    await host('go.example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Verify go.example.com' }))
    expect(await within(item('go.example.com')).findByRole('alert'))
      .toHaveTextContent('TXT record _shrt-verify.go.example.com not found')
    expect(within(item('go.example.com')).getByText('Not verified')).toBeInTheDocument()
  })

  it('deletes a domain after confirming', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/domains': domainList(mkDomain(2, 'go.example.com'), mkDomain(3, 'l.acme.io', true)),
      'DELETE /api/v1/domains/2': [204, null],
    })
    renderAt('/app/domains')
    await host('go.example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Delete go.example.com' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete go.example.com' })
    expect(callsTo(fetchMock, 'DELETE /api/v1/domains/2')).toHaveLength(0) // nothing before confirm
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.queryByText('go.example.com', { selector: 'strong' })).not.toBeInTheDocument()
    expect(screen.getByText('l.acme.io', { selector: 'strong' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Deleted go.example.com.')
    const [[url]] = callsTo(fetchMock, 'DELETE /api/v1/domains/2')
    expect(url).toBe('/api/v1/domains/2')
  })

  it('cancel sends nothing', async () => {
    const fetchMock = loggedIn({ 'GET /api/v1/domains': domainList(mkDomain(2, 'go.example.com')) })
    renderAt('/app/domains')
    await host('go.example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Delete go.example.com' }))
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(callsTo(fetchMock, 'DELETE /api/v1/domains/2')).toHaveLength(0)
  })

  it('409 asks a second explicit confirmation, then deletes with delete_links=true', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/domains': domainList(mkDomain(3, 'l.acme.io', true)),
      'DELETE /api/v1/domains/3': (url) => url.includes('delete_links=true')
        ? [204, null]
        : [409, { detail: 'domain still has links; pass ?delete_links=true to delete them too' }],
    })
    renderAt('/app/domains')
    await host('l.acme.io')
    await userEvent.click(screen.getByRole('button', { name: 'Delete l.acme.io' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))

    // second step: still open, warns about permanent deletion; nothing deleted yet
    const dialog = await screen.findByRole('dialog', { name: 'Delete l.acme.io' })
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/permanently delete/)
    expect(within(dialog).getByRole('alert')).toHaveTextContent(/cannot be undone/)
    expect(screen.getByText('l.acme.io', { selector: 'strong' })).toBeInTheDocument()
    expect(callsTo(fetchMock, 'DELETE /api/v1/domains/3').map(([u]) => u))
      .toEqual(['/api/v1/domains/3'])

    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete domain and its links' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(callsTo(fetchMock, 'DELETE /api/v1/domains/3').map(([u]) => u))
      .toEqual(['/api/v1/domains/3', '/api/v1/domains/3?delete_links=true'])
    expect(screen.queryByText('l.acme.io', { selector: 'strong' })).not.toBeInTheDocument()
  })

  it('cancelling the second confirmation keeps the domain and its links', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/domains': domainList(mkDomain(3, 'l.acme.io', true)),
      'DELETE /api/v1/domains/3': [409, { detail: 'domain still has links' }],
    })
    renderAt('/app/domains')
    await host('l.acme.io')
    await userEvent.click(screen.getByRole('button', { name: 'Delete l.acme.io' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))
    await screen.findByRole('button', { name: 'Delete domain and its links' })
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByText('l.acme.io', { selector: 'strong' })).toBeInTheDocument()
    expect(callsTo(fetchMock, 'DELETE /api/v1/domains/3')).toHaveLength(1)
  })
})

describe('shorten form domain picker', () => {
  it('offers the primary host and only verified domains, and sends domain_id', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links': [200, { items: [], total: 0 }],
      'GET /api/v1/domains': domainList(
        mkDomain(2, 'pending.example.com'), mkDomain(3, 'l.acme.io', true),
      ),
      'POST /api/v1/links': [201, mkLink('xyz', { domain_id: 3, domain: 'l.acme.io', short_url: 'https://l.acme.io/xyz' })],
    })
    renderAt('/app/dashboard')
    const picker = await screen.findByRole('combobox', { name: 'Domain' })
    const options = within(picker).getAllByRole('option').map((o) => o.textContent)
    expect(options).toEqual(['sho.rt', 'l.acme.io'])
    expect(picker).toHaveValue('1') // primary by default

    await userEvent.selectOptions(picker, 'l.acme.io')
    await userEvent.type(screen.getByLabelText('Long URL'), 'https://example.com/long')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(await screen.findByText('l.acme.io/xyz')).toBeInTheDocument()
    const [[, init]] = callsTo(fetchMock, 'POST /api/v1/links')
    expect(JSON.parse(init.body as string)).toEqual({ url: 'https://example.com/long', domain_id: 3 })
  })

  it('the primary host sends no domain_id', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links': [200, { items: [], total: 0 }],
      'GET /api/v1/domains': domainList(mkDomain(3, 'l.acme.io', true)),
      'POST /api/v1/links': [201, mkLink('abc')],
    })
    renderAt('/app/dashboard')
    await screen.findByRole('combobox', { name: 'Domain' })
    await userEvent.type(screen.getByLabelText('Long URL'), 'https://example.com/long')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await screen.findByText('sho.rt/abc')
    const [[, init]] = callsTo(fetchMock, 'POST /api/v1/links')
    expect(JSON.parse(init.body as string)).toEqual({ url: 'https://example.com/long' })
  })

  it('is hidden without verified custom domains', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/links': [200, { items: [], total: 0 }],
      'GET /api/v1/domains': domainList(mkDomain(2, 'pending.example.com')),
    })
    renderAt('/app/dashboard')
    await screen.findByLabelText('Long URL')
    await waitFor(() => expect(callsTo(fetchMock, 'GET /api/v1/domains')).toHaveLength(1))
    // let the response settle, then the picker must still be absent
    await new Promise((r) => setTimeout(r, 0))
    expect(screen.queryByRole('combobox', { name: 'Domain' })).not.toBeInTheDocument()
  })
})

describe('dashboard with custom domains', () => {
  const links = () => ({
    'GET /api/v1/links': [200, {
      items: [
        mkLink('promo', { domain_id: 1, domain: 'sho.rt' }),
        mkLink('promo', { domain_id: 3, domain: 'l.acme.io', short_url: 'https://l.acme.io/promo', url: 'https://acme.io/promo' }),
      ],
      total: 2,
    }] as [number, unknown],
  })

  it("shows each link's domain and passes domain_id to stats, edit, delete and QR", async () => {
    const fetchMock = loggedIn({
      ...links(),
      'PATCH /api/v1/links/promo': (_url, init) =>
        [200, mkLink('promo', { domain_id: 3, domain: 'l.acme.io', short_url: 'https://l.acme.io/promo', ...JSON.parse(init.body as string) })],
      'DELETE /api/v1/links/promo': [204, null],
      'GET /api/v1/links/promo/qr': [200, new Blob(['<svg/>'], { type: 'image/svg+xml' })],
    })
    stubObjectUrls()
    renderAt('/app/dashboard')
    expect(await screen.findByText('l.acme.io/promo')).toBeInTheDocument()
    expect(screen.getByText('sho.rt/promo')).toBeInTheDocument()

    const statsLinks = screen.getAllByRole('link', { name: 'Stats for promo' })
    expect(statsLinks.map((a) => a.getAttribute('href'))).toEqual([
      '/app/links/promo?domain_id=1', '/app/links/promo?domain_id=3',
    ])

    // edit the custom-domain row (second)
    await userEvent.click(screen.getAllByRole('button', { name: 'More actions for promo' })[1])
    await userEvent.click(screen.getByRole('menuitem', { name: 'Edit promo' }))
    const dialog = screen.getByRole('dialog', { name: 'Edit promo' })
    const input = within(dialog).getByLabelText('Destination URL')
    expect(input).toHaveValue('https://acme.io/promo')
    await userEvent.clear(input)
    await userEvent.type(input, 'https://acme.io/new')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(callsTo(fetchMock, 'PATCH /api/v1/links/promo').map(([u]) => u))
      .toEqual(['/api/v1/links/promo?domain_id=3'])
    // only that row changed
    expect(screen.getByText('https://acme.io/new')).toBeInTheDocument()
    expect(screen.getByText('https://example.com/promo')).toBeInTheDocument()

    // QR for the custom-domain row
    await userEvent.click(screen.getAllByRole('button', { name: 'More actions for promo' })[1])
    await userEvent.click(screen.getByRole('menuitem', { name: 'QR code for promo' }))
    await waitFor(() => expect(callsTo(fetchMock, 'GET /api/v1/links/promo/qr')).toHaveLength(1))
    expect(callsTo(fetchMock, 'GET /api/v1/links/promo/qr')[0][0]).toBe(
      '/api/v1/links/promo/qr?format=svg&size=160&domain_id=3')

    // delete the primary row: only it goes away
    await userEvent.click(screen.getAllByRole('button', { name: 'More actions for promo' })[0])
    await userEvent.click(screen.getByRole('menuitem', { name: 'Delete promo' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(screen.queryByText('sho.rt/promo')).not.toBeInTheDocument())
    expect(screen.getByText('l.acme.io/promo')).toBeInTheDocument()
    expect(callsTo(fetchMock, 'DELETE /api/v1/links/promo').map(([u]) => u))
      .toEqual(['/api/v1/links/promo?domain_id=1'])
  })

  it('the stats page passes ?domain_id= to its requests and keeps it when changing range', async () => {
    const stats = (days: number) => ({
      code: 'promo', days, total: 0, bots: 0, by_day: [],
      referrers: [], devices: [], browsers: [], os: [], sources: [],
    })
    const fetchMock = loggedIn({
      'GET /api/v1/links/promo': [200, mkLink('promo', { domain_id: 3, domain: 'l.acme.io', short_url: 'https://l.acme.io/promo' })],
      'GET /api/v1/links/promo/stats': (url) => [200, stats(Number(new URL(url, 'http://x').searchParams.get('days')))],
      'GET /api/v1/links/promo/qr': [200, new Blob(['<svg/>'])],
    })
    stubObjectUrls()
    renderAt('/app/links/promo?domain_id=3')
    expect(await screen.findByText('l.acme.io/promo')).toBeInTheDocument()
    await screen.findByTestId('stats-total')
    await userEvent.click(screen.getByRole('button', { name: '30 days' }))
    await waitFor(() => expect(callsTo(fetchMock, 'GET /api/v1/links/promo/stats')).toHaveLength(2))

    expect(callsTo(fetchMock, 'GET /api/v1/links/promo').map(([u]) => u))
      .toEqual(['/api/v1/links/promo?domain_id=3'])
    expect(callsTo(fetchMock, 'GET /api/v1/links/promo/stats').map(([u]) => u)).toEqual([
      '/api/v1/links/promo/stats?days=7&domain_id=3',
      '/api/v1/links/promo/stats?days=30&domain_id=3',
    ])
    await waitFor(() => expect(callsTo(fetchMock, 'GET /api/v1/links/promo/qr').length).toBeGreaterThan(0))
    expect(callsTo(fetchMock, 'GET /api/v1/links/promo/qr')[0][0]).toBe(
      '/api/v1/links/promo/qr?format=svg&size=192&domain_id=3')
  })
})
