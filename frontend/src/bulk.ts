/** Bulk creation helpers: CSV parsing, row validation and the results CSV. */

export const BULK_MAX = 100
export const MAX_DAYS = 3650
const ALIAS_RE = /^[A-Za-z0-9_-]{3,32}$/
// Must match the backend's schemas.RESERVED. testdata/reserved_aliases.json is the shared
// copy; bulk.test.ts and backend/tests/test_shared_vectors.py each check their list against it.
export const RESERVED_ALIASES: readonly string[] = [
  'api', 'app', 'assets', 'docs', 'favicon.ico', 'healthz', 'metrics', 'openapi.json', 'redoc', 'static',
]
const RESERVED = new Set(RESERVED_ALIASES)

export interface BulkRow {
  /** 1-based line (paste) or record (CSV) number in the source. */
  line: number
  url: string
  alias: string
  days: string
}

export interface CheckedRow extends BulkRow {
  errors: string[]
}

/**
 * RFC 4180-style parser: commas, double-quoted fields with `""` escapes and embedded
 * commas/newlines, LF or CRLF line ends. Blank lines are skipped. Returns the records.
 */
export function parseCsv(text: string): string[][] {
  const records: string[][] = []
  let record: string[] = []
  let field = ''
  let quoted = false
  let i = 0
  const endRecord = () => {
    record.push(field)
    if (!(record.length === 1 && record[0].trim() === '')) records.push(record)
    record = []
    field = ''
  }
  const src = text.replace(/^﻿/, '') // BOM from spreadsheet exports
  while (i < src.length) {
    const c = src[i]
    if (quoted) {
      if (c === '"') {
        if (src[i + 1] === '"') { field += '"'; i += 2; continue }
        quoted = false
      } else {
        field += c
      }
      i += 1
      continue
    }
    if (c === '"' && field.trim() === '') { quoted = true; field = '' }
    else if (c === ',') { record.push(field); field = '' }
    else if (c === '\n' || c === '\r') {
      endRecord()
      if (c === '\r' && src[i + 1] === '\n') i += 1
    } else field += c
    i += 1
  }
  if (field !== '' || record.length) endRecord()
  return records
}

/** CSV upload: `url[,alias,expires_in_days]`, optional header row, extra columns ignored. */
export function rowsFromCsv(text: string): BulkRow[] {
  const records = parseCsv(text)
  const header = records[0]?.[0]?.trim().toLowerCase() === 'url'
  return records.slice(header ? 1 : 0).map((r, i) => ({
    line: i + 1,
    url: (r[0] ?? '').trim(),
    alias: (r[1] ?? '').trim(),
    days: (r[2] ?? '').trim(),
  }))
}

/** Pasted text: one URL per line, blank lines skipped. */
export function rowsFromPaste(text: string): BulkRow[] {
  return text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean)
    .map((url, i) => ({ line: i + 1, url, alias: '', days: '' }))
}

export function validateUrl(url: string): string | undefined {
  if (!url) return 'URL is required'
  try {
    const u = new URL(url)
    if ((u.protocol !== 'http:' && u.protocol !== 'https:') || !u.hostname) throw new Error()
  } catch {
    return 'not an http(s) URL'
  }
}

export function validateAlias(alias: string): string | undefined {
  if (!alias) return
  if (!ALIAS_RE.test(alias)) return "alias must be 3-32 letters, digits, '-' or '_'"
  if (RESERVED.has(alias.toLowerCase())) return 'alias is reserved'
}

export function validateDays(days: string): string | undefined {
  if (!days) return
  const n = Number(days)
  if (!/^\d+$/.test(days) || n < 1 || n > MAX_DAYS) return `days must be a whole number 1-${MAX_DAYS}`
}

/** Flags every problem the server would reject, plus repeated aliases and the 100 limit. */
export function checkRows(rows: BulkRow[]): CheckedRow[] {
  const seen = new Set<string>()
  let valid = 0
  return rows.map((row) => {
    const errors = [validateUrl(row.url), validateAlias(row.alias), validateDays(row.days)]
      .filter((e): e is string => Boolean(e))
    if (row.alias && !errors.length) {
      if (seen.has(row.alias)) errors.push('alias repeated in this batch')
      seen.add(row.alias)
    }
    if (!errors.length && ++valid > BULK_MAX) errors.push(`over the ${BULK_MAX}-link limit`)
    return { ...row, errors }
  })
}

/** One CSV cell: formula-like values get a leading `'`, then RFC 4180 quoting. */
export function csvCell(value: string | number | null | undefined): string {
  let s = value == null ? '' : String(value)
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

export const toCsv = (rows: (string | number | null | undefined)[][]) =>
  rows.map((r) => r.map(csvCell).join(',')).join('\r\n') + '\r\n'
