// Abuse reports: the public report call and the admin moderation queue (M8 D).
import { json, request } from './api'

export const REPORT_CATEGORIES = ['phishing', 'malware', 'spam', 'illegal', 'other'] as const
export type ReportCategory = (typeof REPORT_CATEGORIES)[number]
export const REPORT_DETAILS_MAX = 1000
export const DISABLE_REASON_MAX = 255

export interface ReportInput {
  short_url: string
  category: ReportCategory
  details: string
  reporter_email: string | null
  /** Honeypot: a field only bots fill. Always sent, empty for people. */
  website: string
}

/** Always resolves for a well-formed report (the server answers 202 whatever it did with it). */
export const submitReport = (input: ReportInput) =>
  json<Record<string, never>>('POST', '/api/v1/reports', input, { redirectOn401: false })

export interface ReportGroup {
  host: string
  code: string
  link_id: number | null
  short_url: string
  /** Destination host only: the full target may itself be the malicious part. */
  url_host: string | null
  owner_email: string | null
  count: number
  categories: Record<string, number>
  first_at: string
  last_at: string
  disabled: boolean
  sample_details: string[]
}

export interface ReportGroupPage {
  groups: ReportGroup[]
  next_cursor: string | null
}

export type ReportStatus = 'open' | 'dismissed' | 'actioned'

export interface ReportItem {
  id: number
  category: string
  details: string
  reporter_email: string | null
  created_at: string
  status: string
}

export interface ReportedLink {
  id: number
  short_url: string
  url: string
  owner_email: string | null
  disabled: boolean
  disabled_reason: string | null
  disabled_at: string | null
  flagged: boolean
}

export interface ReportDetail {
  reports: ReportItem[]
  link: ReportedLink | null
}

export const listReportGroups = (status: ReportStatus, cursor?: string | null) => {
  const q = new URLSearchParams({ status })
  if (cursor) q.set('cursor', cursor)
  return request<ReportGroupPage>(`/api/v1/admin/reports?${q}`)
}

export const getReportDetail = (host: string, code: string) =>
  request<ReportDetail>(`/api/v1/admin/reports/${encodeURIComponent(host)}/${encodeURIComponent(code)}`)

export const dismissReports = (host: string, code: string) =>
  json<{ updated: number }>('POST', '/api/v1/admin/reports/dismiss', { host, code })

export const disableLink = (linkId: number, reason: string) =>
  json<{ link_id: number; disabled_at: string }>(
    'POST', `/api/v1/admin/links/${linkId}/disable`, { reason },
  )

export const enableLink = (linkId: number) =>
  request<{ link_id: number }>(`/api/v1/admin/links/${linkId}/enable`, { method: 'POST' })
