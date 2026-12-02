export interface Link {
  code: string
  short_url: string
  url: string
  clicks: number
  created_at: string
  expires_at: string | null
}

export interface LinkPage {
  items: Link[]
  total: number
}

export interface User {
  id: number
  email: string
  created_at: string
}

export interface CreateLinkInput {
  url: string
  alias?: string
  expires_in_days?: number
}

export interface Credentials {
  email: string
  password: string
}

const BASE = (import.meta.env.VITE_API_BASE ?? '').replace(/\/$/, '')
const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

// Called when an authenticated request comes back 401 (session missing or expired).
// The app registers a handler that clears auth state and routes to /app/login;
// without one we fall back to a full page navigation.
type UnauthorizedHandler = () => void
let onUnauthorized: UnauthorizedHandler | null = null
export function setUnauthorizedHandler(fn: UnauthorizedHandler | null) {
  onUnauthorized = fn
}

interface RequestOptions extends RequestInit {
  /** Redirect to login on 401. Off for /auth/me (probe) and /auth/login (bad password). */
  redirectOn401?: boolean
}

async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { redirectOn401 = true, ...init } = opts
  const method = (init.method ?? 'GET').toUpperCase()
  const headers: Record<string, string> = { ...(init.headers as Record<string, string>) }
  if (init.body !== undefined) headers['Content-Type'] = 'application/json'
  // CSRF: the backend rejects cookie-authenticated mutations without this header.
  if (!SAFE_METHODS.has(method)) headers['X-Requested-With'] = 'XMLHttpRequest'

  const res = await fetch(`${BASE}${path}`, { ...init, method, headers, credentials: 'include' })
  const body = res.status === 204 ? null : await res.json().catch(() => null)
  if (!res.ok) {
    if (res.status === 401 && redirectOn401) {
      if (onUnauthorized) onUnauthorized()
      else window.location.assign('/app/login')
    }
    const detail = body?.detail
    const msg = Array.isArray(detail)
      ? detail.map((d: { msg: string }) => d.msg.replace(/^Value error, /, '')).join('; ')
      : typeof detail === 'string'
        ? detail
        : `Request failed (${res.status})`
    throw new ApiError(res.status, msg)
  }
  return body as T
}

export const register = (input: Credentials) =>
  request<User>('/api/v1/auth/register', {
    method: 'POST', body: JSON.stringify(input), redirectOn401: false,
  })

export const login = (input: Credentials) =>
  request<User>('/api/v1/auth/login', {
    method: 'POST', body: JSON.stringify(input), redirectOn401: false,
  })

export const logout = () =>
  request<null>('/api/v1/auth/logout', { method: 'POST', redirectOn401: false })

/** Current user, or null when not logged in. */
export const me = () =>
  request<User>('/api/v1/auth/me', { redirectOn401: false }).catch((e) => {
    if (e instanceof ApiError && e.status === 401) return null
    throw e
  })

export const createLink = (input: CreateLinkInput) =>
  request<Link>('/api/v1/links', { method: 'POST', body: JSON.stringify(input) })

export const listLinks = (limit = 20, offset = 0) =>
  request<LinkPage>(`/api/v1/links?limit=${limit}&offset=${offset}`)

export const getLink = (code: string) =>
  request<Link>(`/api/v1/links/${encodeURIComponent(code)}`)

export type StatsRange = 7 | 30 | 90
export const STATS_RANGES: StatsRange[] = [7, 30, 90]

export interface DayCount {
  date: string // YYYY-MM-DD, UTC
  count: number
}

export interface Bucket {
  name: string
  count: number
}

export interface LinkStats {
  code: string
  days: number
  total: number
  bots: number
  by_day: DayCount[]
  referrers: Bucket[]
  devices: Bucket[]
  browsers: Bucket[]
  os: Bucket[]
  sources: Bucket[]
}

export const getLinkStats = (code: string, days: StatsRange = 7) =>
  request<LinkStats>(`/api/v1/links/${encodeURIComponent(code)}/stats?days=${days}`)
