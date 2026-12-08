import { render } from '@testing-library/react'
import { createElement } from 'react'
import { MemoryRouter } from 'react-router'
import { vi } from 'vitest'
import App from '../App'

export const user = { id: 1, email: 'me@example.com', created_at: '2026-01-01T00:00:00Z',
  email_verified: true, totp_enabled: false, is_admin: false, verification_required: false,
}

export const mkLink = (code: string, extra: Record<string, unknown> = {}) => ({
  code, short_url: `http://sho.rt/${code}`, url: `https://example.com/${code}`,
  clicks: 0, created_at: '2026-01-01T00:00:00Z', expires_at: null,
  has_password: false, max_clicks: null, uses: 0, flagged: false, flag_reason: null,
  disabled: false, disabled_reason: null, ...extra,
})

type Reply = [number, unknown] | ((url: string, init: RequestInit) => [number, unknown])

/**
 * Stub fetch with a route table keyed by "METHOD /path" (query string ignored).
 * `GET /api/v1/auth/me` defaults to 401 (logged out) unless overridden.
 */
export function mockApi(routes: Record<string, Reply> = {}) {
  const table: Record<string, Reply> = { 'GET /api/v1/auth/me': [401, { detail: 'not authenticated' }], ...routes }
  const fn = vi.fn(async (url: string, init: RequestInit = {}) => {
    const key = `${(init.method ?? 'GET').toUpperCase()} ${url.split('?')[0]}`
    const entry = table[key]
    if (!entry) throw new Error(`unmocked request: ${key}`)
    const [status, body] = typeof entry === 'function' ? entry(url, init) : entry
    return {
      ok: status < 400, status, json: async () => body,
      blob: async () => (body instanceof Blob ? body : new Blob([JSON.stringify(body)])),
    } as Response
  })
  vi.stubGlobal('fetch', fn)
  return fn
}

export const loggedIn = (routes: Record<string, Reply> = {}) =>
  mockApi({ 'GET /api/v1/auth/me': [200, user], ...routes })

export function renderAt(path = '/') {
  return render(createElement(MemoryRouter, { initialEntries: [path] }, createElement(App)))
}

/** Calls made to a given "METHOD /path". */
export const callsTo = (fn: ReturnType<typeof mockApi>, key: string) =>
  fn.mock.calls.filter(([url, init]) =>
    `${((init as RequestInit | undefined)?.method ?? 'GET').toUpperCase()} ${(url as string).split('?')[0]}` === key)

// ---------------------------------------------------------------------------------------
// M8: feature agents append their own mock blocks below (A: account, B: API keys, D: reports
// and admin). Leave everything above untouched so parallel branches merge cleanly.

// ---- M8 D: abuse reports and the admin queue ----
export const adminUser = { ...user, is_admin: true, totp_enabled: true }

export const mkReportGroup = (code: string, extra: Record<string, unknown> = {}) => ({
  host: 'sho.rt', code, link_id: 7, short_url: `http://sho.rt/${code}`, url_host: 'evil.example',
  owner_email: 'owner@example.com', count: 2, categories: { phishing: 2 },
  first_at: '2026-01-01T00:00:00Z', last_at: '2026-01-02T00:00:00Z', disabled: false,
  sample_details: ['fake login page'], ...extra,
})
