// API keys (M8 B): cookie-session CRUD under /api/v1/keys. A key itself can never call these.
import { request } from './api'

export const API_KEY_SCOPES = ['links:read', 'links:write', 'stats:read'] as const
export type ApiKeyScope = (typeof API_KEY_SCOPES)[number]

/** What each scope allows, shown next to its checkbox. */
export const SCOPE_HELP: Record<ApiKeyScope, string> = {
  'links:read': 'List, view, export and get QR codes for your links',
  'links:write': 'Create (single and bulk), edit and delete links',
  'stats:read': 'Read click statistics',
}

export const EXPIRY_OPTIONS: { days: number | null; label: string }[] = [
  { days: 30, label: '30 days' },
  { days: 90, label: '90 days' },
  { days: 365, label: '1 year' },
  { days: null, label: 'Never' },
]

/** A key as listed: only the public prefix, never the secret. */
export interface ApiKey {
  id: number
  name: string
  prefix: string
  scopes: ApiKeyScope[]
  created_at: string
  last_used_at: string | null
  expires_at: string | null
  revoked_at: string | null
}

/** The create response: `key` is the full secret and is returned exactly once. */
export interface CreatedApiKey extends ApiKey {
  key: string
}

export interface CreateApiKeyInput {
  name: string
  scopes: ApiKeyScope[]
  expires_in_days: number | null
}

export const MAX_ACTIVE_KEYS = 25

export const listApiKeys = () => request<ApiKey[]>('/api/v1/keys')

export const createApiKey = (input: CreateApiKeyInput) =>
  request<CreatedApiKey>('/api/v1/keys', { method: 'POST', body: JSON.stringify(input) })

export const revokeApiKey = (id: number) =>
  request<null>(`/api/v1/keys/${id}`, { method: 'DELETE' })

export type KeyStatus = 'active' | 'revoked' | 'expired'

export function keyStatus(k: ApiKey, now = Date.now()): KeyStatus {
  if (k.revoked_at) return 'revoked'
  if (k.expires_at && new Date(k.expires_at).getTime() <= now) return 'expired'
  return 'active'
}
