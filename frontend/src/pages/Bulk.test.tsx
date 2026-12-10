import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { callsTo, loggedIn, mkLink, mockApi, renderAt } from '../test/api-mock'

const domains = (...extra: { id: number; hostname: string; verified: boolean }[]) => [200, {
  primary: { id: 1, hostname: 'sho.rt' },
  items: extra.map((d) => ({ ...d, verified_at: null, created_at: '', txt_name: '', txt_value: '', cname_target: '' })),
}] as [number, unknown]

let saved: Blob[]

beforeEach(() => {
  saved = []
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn((b: Blob) => { saved.push(b); return 'blob:mock/1' })
    static revokeObjectURL = vi.fn()
  })
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const table = (name: string) => screen.getByRole('table', { name })
const bodyRows = (name: string) => within(table(name)).getAllByRole('row').slice(1)
const sentItems = (fetchMock: ReturnType<typeof mockApi>) =>
  JSON.parse(callsTo(fetchMock, 'POST /api/v1/links/bulk')[0][1].body as string).items

describe('bulk page', () => {
  it('is linked from the header and requires login', async () => {
    loggedIn({ 'GET /api/v1/domains': domains(), 'GET /api/v1/links': [200, { items: [], total: 0 }] })
    renderAt('/app/dashboard')
    await userEvent.click(await screen.findByRole('link', { name: 'Bulk' }))
    expect(await screen.findByRole('heading', { name: 'Bulk create' })).toBeInTheDocument()
  })

  it('redirects anonymous users to login', async () => {
    mockApi()
    renderAt('/app/bulk')
    expect(await screen.findByRole('heading', { name: /log in/i })).toBeInTheDocument()
  })

  it('previews pasted URLs, skips invalid ones and shows per-row results', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/domains': domains(),
      'POST /api/v1/links/bulk': [200, {
        created: 1, failed: 1,
        results: [
          { index: 0, ok: true, link: mkLink('abc', { short_url: 'http://sho.rt/abc' }), error: null },
          { index: 1, ok: false, link: null, error: { status: 429, detail: 'rate limit exceeded' } },
        ],
      }],
    })
    renderAt('/app/bulk')
    const box = await screen.findByLabelText('URLs, one per line')
    await userEvent.type(box, 'https://a.example{Enter}{Enter}not a url{Enter}https://b.example')

    expect(screen.getByRole('status')).toHaveTextContent('2 of 3 rows ready; rows with problems are skipped.')
    const preview = bodyRows('Preview')
    expect(preview).toHaveLength(3)
    expect(preview[1]).toHaveTextContent('not an http(s) URL')
    expect(preview[0]).toHaveTextContent('OK')

    await userEvent.click(screen.getByRole('button', { name: 'Create 2 links' }))
    expect(await screen.findByText('Created 1 of 2 links.')).toBeInTheDocument()
    expect(sentItems(fetchMock)).toEqual([{ url: 'https://a.example' }, { url: 'https://b.example' }])
    const results = bodyRows('Results')
    expect(within(results[0]).getByRole('link', { name: 'http://sho.rt/abc' })).toBeInTheDocument()
    expect(results[1]).toHaveTextContent('https://b.example')
    expect(results[1]).toHaveTextContent('429: rate limit exceeded')
  })

  it('reads an uploaded CSV and sends alias, days and the chosen domain', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/domains': domains({ id: 2, hostname: 'go.example.com', verified: true },
        { id: 3, hostname: 'pending.example.com', verified: false }),
      'POST /api/v1/links/bulk': [200, {
        created: 1, failed: 1,
        results: [
          { index: 0, ok: true, link: mkLink('-cmd', { short_url: 'http://go.example.com/-cmd' }) },
          { index: 1, ok: false, error: { status: 409, detail: 'alias already taken' } },
        ],
      }],
    })
    renderAt('/app/bulk')
    const picker = await screen.findByRole('combobox', { name: 'Domain' })
    expect(within(picker).getAllByRole('option').map((o) => o.textContent)).toEqual(['sho.rt', 'go.example.com'])
    await userEvent.selectOptions(picker, 'go.example.com')

    const csv = 'url,alias,expires_in_days\n"https://a.example/?q=a,b",-cmd,7\nhttps://b.example,taken\nhttps://c.example,x,0\n'
    const file = new File([csv], 'links.csv', { type: 'text/csv' })
    await userEvent.upload(screen.getByLabelText(/upload a CSV/), file)

    expect(await screen.findByText('links.csv')).toBeInTheDocument()
    expect(screen.queryByLabelText('URLs, one per line')).not.toBeInTheDocument()
    expect(bodyRows('Preview')[2]).toHaveTextContent("alias must be 3-32 letters")
    await userEvent.click(screen.getByRole('button', { name: 'Create 2 links' }))
    await screen.findByText('Created 1 of 2 links.')
    expect(sentItems(fetchMock)).toEqual([
      { url: 'https://a.example/?q=a,b', alias: '-cmd', expires_in_days: 7, domain_id: 2 },
      { url: 'https://b.example', alias: 'taken', domain_id: 2 },
    ])

    // results CSV: client-generated, quoted and formula-guarded
    await userEvent.click(screen.getByRole('button', { name: 'Download results CSV' }))
    await waitFor(() => expect(saved).toHaveLength(1))
    expect(await saved[0].text()).toBe(
      'line,url,alias,expires_in_days,status,short_url,error\r\n'
      + `1,"https://a.example/?q=a,b",'-cmd,7,created,http://go.example.com/-cmd,\r\n`
      + '2,https://b.example,taken,,409,,alias already taken\r\n',
    )
  })

  it('flags the reserved alias metrics in the preview and does not send that row', async () => {
    const fetchMock = loggedIn({
      'GET /api/v1/domains': domains(),
      'POST /api/v1/links/bulk': [200, { created: 1, failed: 0, results: [{ index: 0, ok: true, link: mkLink('fine'), error: null }] }],
    })
    renderAt('/app/bulk')
    await screen.findByLabelText('URLs, one per line')
    const csv = 'url,alias\nhttps://a.example,metrics\nhttps://b.example,fine\n'
    await userEvent.upload(screen.getByLabelText(/upload a CSV/), new File([csv], 'links.csv', { type: 'text/csv' }))

    const preview = bodyRows('Preview')
    expect(preview[0]).toHaveTextContent('alias is reserved')
    expect(preview[1]).toHaveTextContent('OK')
    await userEvent.click(screen.getByRole('button', { name: 'Create 1 link' }))
    await screen.findByText('Created 1 of 1 links.')
    expect(sentItems(fetchMock)).toEqual([{ url: 'https://b.example', alias: 'fine' }])
  })

  it('shows a request error and keeps the preview', async () => {
    loggedIn({
      'GET /api/v1/domains': domains(),
      'POST /api/v1/links/bulk': [422, { detail: [{ msg: 'List should have at most 100 items' }] }],
    })
    renderAt('/app/bulk')
    await userEvent.type(await screen.findByLabelText('URLs, one per line'), 'https://a.example')
    await userEvent.click(screen.getByRole('button', { name: 'Create 1 link' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('List should have at most 100 items')
    expect(table('Preview')).toBeInTheDocument()
  })
})
