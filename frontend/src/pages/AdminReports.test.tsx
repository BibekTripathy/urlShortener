import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { adminUser, callsTo, mkReportGroup, mockApi, renderAt } from '../test/api-mock'

afterEach(() => vi.unstubAllGlobals())

const LIST = 'GET /api/v1/admin/reports'
const me = { 'GET /api/v1/auth/me': [200, adminUser] as [number, unknown] }
const page = (...groups: unknown[]) => [200, { groups, next_cursor: null }] as [number, unknown]
const bodyOf = (call: unknown[]) => JSON.parse((call[1] as RequestInit).body as string)

describe('admin report queue', () => {
  it('lists groups with counts, categories, owner and sample text', async () => {
    mockApi({ ...me, [LIST]: page(mkReportGroup('abc', { count: 3, categories: { phishing: 2, spam: 1 } })) })
    renderAt('/app/admin/reports')
    const row = await screen.findByRole('listitem', { name: 'http://sho.rt/abc' })
    expect(within(row).getByText('3 reports')).toBeInTheDocument()
    expect(within(row).getByText('phishing ×2')).toBeInTheDocument()
    expect(within(row).getByText('spam ×1')).toBeInTheDocument()
    expect(row).toHaveTextContent('owner@example.com')
    expect(row).toHaveTextContent('Points to evil.example')
    expect(within(row).getByText('fake login page')).toBeInTheDocument()
  })

  it('expands a group to the individual reports', async () => {
    mockApi({
      ...me, [LIST]: page(mkReportGroup('abc')),
      'GET /api/v1/admin/reports/sho.rt/abc': [200, {
        reports: [{ id: 1, category: 'phishing', details: 'steals logins', reporter_email: 'r@example.org',
          created_at: '2026-01-02T00:00:00Z', status: 'open' }],
        link: { id: 7, short_url: 'http://sho.rt/abc', url: 'https://evil.example/login',
          owner_email: 'owner@example.com', disabled: false, disabled_reason: null, disabled_at: null, flagged: false },
      }],
    })
    const user = userEvent.setup()
    renderAt('/app/admin/reports')
    await user.click(await screen.findByRole('button', { name: 'Show reports' }))
    expect(await screen.findByText('steals logins')).toBeInTheDocument()
    expect(screen.getByText('https://evil.example/login')).toBeInTheDocument()
  })

  it('dismisses a group and reloads the queue', async () => {
    let n = 0
    const fn = mockApi({
      ...me,
      [LIST]: () => (n++ === 0 ? page(mkReportGroup('abc')) : page()),
      'POST /api/v1/admin/reports/dismiss': [200, { updated: 2 }],
    })
    const user = userEvent.setup()
    renderAt('/app/admin/reports')
    await user.click(await screen.findByRole('button', { name: 'Dismiss' }))
    expect(await screen.findByText('No open reports.')).toBeInTheDocument()
    expect(bodyOf(callsTo(fn, 'POST /api/v1/admin/reports/dismiss')[0])).toEqual({ host: 'sho.rt', code: 'abc' })
  })

  it('asks for a reason before disabling', async () => {
    const fn = mockApi({
      ...me, [LIST]: page(mkReportGroup('abc')),
      'POST /api/v1/admin/links/7/disable': [200, { link_id: 7, disabled_at: '2026-01-03T00:00:00Z' }],
    })
    const user = userEvent.setup()
    renderAt('/app/admin/reports')
    await user.click(await screen.findByRole('button', { name: 'Disable' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('button', { name: 'Disable link' })).toBeDisabled()
    await user.type(within(dialog).getByLabelText('Reason'), 'phishing page')
    await user.click(within(dialog).getByRole('button', { name: 'Disable link' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(bodyOf(callsTo(fn, 'POST /api/v1/admin/links/7/disable')[0])).toEqual({ reason: 'phishing page' })
  })

  it('re-enables a disabled link', async () => {
    const fn = mockApi({
      ...me, [LIST]: page(mkReportGroup('abc', { disabled: true })),
      'POST /api/v1/admin/links/7/enable': [200, { link_id: 7 }],
    })
    const user = userEvent.setup()
    renderAt('/app/admin/reports')
    const row = await screen.findByRole('listitem', { name: 'http://sho.rt/abc' })
    expect(within(row).getByText('Disabled')).toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'Disable' })).not.toBeInTheDocument()
    await user.click(within(row).getByRole('button', { name: 'Re-enable' }))
    await waitFor(() => expect(callsTo(fn, 'POST /api/v1/admin/links/7/enable')).toHaveLength(1))
  })

  it('has no disable button for a code that is not a link', async () => {
    mockApi({ ...me, [LIST]: page(mkReportGroup('ghost', { link_id: null, url_host: null, owner_email: null })) })
    renderAt('/app/admin/reports')
    const row = await screen.findByRole('listitem', { name: 'http://sho.rt/ghost' })
    expect(within(row).queryByRole('button', { name: 'Disable' })).not.toBeInTheDocument()
    expect(row).toHaveTextContent('No such link')
  })

  it('explains the two-factor requirement with a link to Settings', async () => {
    mockApi({ ...me, [LIST]: [403, { detail: 'admin access requires two-factor authentication' }] })
    renderAt('/app/admin/reports')
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/two-factor/i)
    expect(within(alert).getByRole('link')).toHaveAttribute('href', '/app/settings')
  })

  it('tells a non-admin they are not an admin', async () => {
    mockApi({ ...me, [LIST]: [403, { detail: 'admin only' }] })
    renderAt('/app/admin/reports')
    expect(await screen.findByRole('alert')).toHaveTextContent('You are not an admin.')
  })

  it('loads more with the cursor', async () => {
    const fn = mockApi({
      ...me,
      [LIST]: (url) => url.includes('cursor=c1')
        ? page(mkReportGroup('two'))
        : [200, { groups: [mkReportGroup('one')], next_cursor: 'c1' }],
    })
    const user = userEvent.setup()
    renderAt('/app/admin/reports')
    await user.click(await screen.findByRole('button', { name: 'Load more' }))
    expect(await screen.findByRole('listitem', { name: 'http://sho.rt/two' })).toBeInTheDocument()
    expect(screen.getByRole('listitem', { name: 'http://sho.rt/one' })).toBeInTheDocument()
    expect(callsTo(fn, LIST)).toHaveLength(2)
  })
})
