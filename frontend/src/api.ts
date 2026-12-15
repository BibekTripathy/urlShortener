export interface Link {
  code: string
  /** Domain the short URL lives on (the primary host or one of my custom domains). */
  domain_id: number
  domain: string
  short_url: string
  url: string
  clicks: number
  created_at: string
  expires_at: string | null
  /** Visitors must enter a password first (the password itself is never returned). */
  has_password: boolean
  /** Redirect budget; null = unlimited. `uses` counts redirects spent against it. */
  max_clicks: number | null
  uses: number
  /** The target is on a threat feed: redirects show a "link disabled" page. */
  flagged: boolean
  flag_reason: string | null
  /** An admin took the link down (abuse report): redirects answer 403 with the moderation page. */
  disabled: boolean
  disabled_reason: string | null
}

export interface LinkPage {
  items: Link[]
  total: number
}

export interface User {
  id: number
  email: string
  created_at: string
  email_verified: boolean
  totp_enabled: boolean
  is_admin: boolean
  /** The server requires a verified email before creating links. */
  verification_required: boolean
}

export interface CreateLinkInput {
  url: string
  alias?: string
  expires_in_days?: number
  /** One of my verified custom domains; omitted = the primary host. */
  domain_id?: number
  /** 4–128 characters. */
  password?: string
  /** 1–1,000,000. */
  max_clicks?: number
}

/** PATCH body: omitted fields stay unchanged; `expires_at: null` means never expires,
 *  `password: null` removes the password, `max_clicks: null` removes the limit. */
export interface UpdateLinkInput {
  url?: string
  expires_at?: string | null
  password?: string | null
  max_clicks?: number | null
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

function handle401(status: number, redirectOn401: boolean) {
  if (status === 401 && redirectOn401) {
    if (onUnauthorized) onUnauthorized()
    else window.location.assign('/app/login')
  }
}

function errorMessage(status: number, body: { detail?: unknown } | null): string {
  const detail = body?.detail
  return Array.isArray(detail)
    ? detail.map((d: { msg: string }) => d.msg.replace(/^Value error, /, '')).join('; ')
    : typeof detail === 'string'
      ? detail
      : `Request failed (${status})`
}

/** One fetch with the shared headers, credentials and error path; returns the OK response. */
async function send(path: string, init: RequestInit, redirectOn401: boolean): Promise<Response> {
  const method = (init.method ?? 'GET').toUpperCase()
  const headers: Record<string, string> = { ...(init.headers as Record<string, string>) }
  if (init.body !== undefined) headers['Content-Type'] = 'application/json'
  // CSRF: the backend rejects cookie-authenticated mutations without this header.
  if (!SAFE_METHODS.has(method)) headers['X-Requested-With'] = 'XMLHttpRequest'

  const res = await fetch(`${BASE}${path}`, { ...init, method, headers, credentials: 'include' })
  if (!res.ok) {
    handle401(res.status, redirectOn401)
    throw new ApiError(res.status, errorMessage(res.status, await res.json().catch(() => null)))
  }
  return res
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { redirectOn401 = true, ...init } = opts
  const res = await send(path, init, redirectOn401)
  return (res.status === 204 ? null : await res.json().catch(() => null)) as T
}

/** Request with a JSON body (omitted when `body` is undefined); `opts` carries redirectOn401. */
export const json = <T>(
  method: string, path: string, body?: unknown, opts: { redirectOn401?: boolean } = {},
) =>
  request<T>(path, {
    ...opts, method, ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  })

/** What register / login / the MFA step return: just the identity. The account flags
 *  (verified, 2FA, admin) come only from `me()`, which the auth provider calls afterwards. */
export interface BasicUser {
  id: number
  email: string
  created_at: string
}

/** Login step one for an account with 2FA: no session yet, finish with `loginMfa`. */
export interface MfaRequired {
  mfa_required: true
}

export const register = (input: Credentials) =>
  json<BasicUser>('POST', '/api/v1/auth/register', input, { redirectOn401: false })

export const login = (input: Credentials) =>
  json<BasicUser | MfaRequired>('POST', '/api/v1/auth/login', input, { redirectOn401: false })

/** Login step two: a 6-digit authenticator code or a recovery code. */
export const loginMfa = (code: string) =>
  json<BasicUser>('POST', '/api/v1/auth/login/mfa', { code }, { redirectOn401: false })

export const logout = () =>
  request<null>('/api/v1/auth/logout', { method: 'POST', redirectOn401: false })

/** Current user, or null when not logged in. */
export const me = () =>
  request<User>('/api/v1/auth/me', { redirectOn401: false }).catch((e) => {
    if (e instanceof ApiError && e.status === 401) return null
    throw e
  })

export const createLink = (input: CreateLinkInput) =>
  json<Link>('POST', '/api/v1/links', input)

export const listLinks = (limit = 20, offset = 0) =>
  request<LinkPage>(`/api/v1/links?limit=${limit}&offset=${offset}`)

/**
 * `/links/{code}…` path for one of my links. A code is unique per domain, so pass the
 * link's `domain_id` to pick one when I own the same code on several domains (else 409).
 */
function linkPath(code: string, suffix = '', query: Record<string, string | number | undefined> = {}) {
  const qs = Object.entries(query)
    .filter(([, v]) => v !== undefined)
    .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`)
    .join('&')
  return `/api/v1/links/${encodeURIComponent(code)}${suffix}${qs ? `?${qs}` : ''}`
}

export const getLink = (code: string, domainId?: number) =>
  request<Link>(linkPath(code, '', { domain_id: domainId }))

export const updateLink = (code: string, input: UpdateLinkInput, domainId?: number) =>
  json<Link>('PATCH', linkPath(code, '', { domain_id: domainId }), input)

/** Soft delete: the short link then answers 410 Gone and its code can't be reused. */
export const deleteLink = (code: string, domainId?: number) =>
  request<null>(linkPath(code, '', { domain_id: domainId }), { method: 'DELETE' })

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

export const getLinkStats = (code: string, days: StatsRange = 7, domainId?: number) =>
  request<LinkStats>(linkPath(code, '/stats', { days, domain_id: domainId }))

export type QrFormat = 'svg' | 'png'
export const QR_FORMATS: QrFormat[] = ['svg', 'png']

/** QR image for one of my links (encodes `short_url?src=qr`), as a Blob. */
export async function getQr(
  code: string, format: QrFormat = 'svg', size = 256, domainId?: number,
): Promise<Blob> {
  const res = await send(linkPath(code, '/qr', { format, size, domain_id: domainId }), {}, true)
  return res.blob()
}

export interface Domain {
  id: number
  hostname: string
  verified: boolean
  verified_at: string | null
  created_at: string
  /** TXT record name (`_shrt-verify.<hostname>`) whose value must be `txt_value`. */
  txt_name: string
  txt_value: string
  /** The hostname must be a CNAME to this host. */
  cname_target: string
}

export interface DomainList {
  primary: { id: number; hostname: string }
  items: Domain[]
}

export const listDomains = () => request<DomainList>('/api/v1/domains')

export const addDomain = (hostname: string) =>
  json<Domain>('POST', '/api/v1/domains', { hostname })

/** Checks DNS; a 422 ApiError's message says which record is missing. */
export const verifyDomain = (id: number) =>
  request<Domain>(`/api/v1/domains/${id}/verify`, { method: 'POST' })

/**
 * 409 while the domain still has links. `deleteLinks: true` PERMANENTLY deletes those
 * links and their clicks along with the domain.
 */
export const deleteDomain = (id: number, deleteLinks = false) =>
  request<null>(`/api/v1/domains/${id}${deleteLinks ? '?delete_links=true' : ''}`, { method: 'DELETE' })

export interface BulkItemResult {
  /** Position in the submitted `items`. */
  index: number
  ok: boolean
  link?: Link | null
  /** What the single-create endpoint would have answered (409 taken alias, 429 rate limit…). */
  error?: { status: number; detail: string } | null
}

export interface BulkResponse {
  results: BulkItemResult[]
  created: number
  failed: number
}

/** Up to 100 links in one request; always 200 with a result per item, in order. */
export const createLinksBulk = (items: CreateLinkInput[]) =>
  json<BulkResponse>('POST', '/api/v1/links/bulk', { items })

/** CSV of all my links (a plain GET download: the session cookie authenticates it). */
export const EXPORT_CSV_URL = `${BASE}/api/v1/links/export.csv`
