/** Bulk creation helpers: CSV parsing, row validation and the results CSV. */

export const BULK_MAX = 100
const MAX_DAYS = 3650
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

const USERINFO_ERROR = 'url must not contain a username or password'
const LOCAL_ERROR = 'url must not point to a local or private address'

/** [network, prefix length] ranges that Python's `ipaddress` calls loopback/private/link-local/
 *  unspecified (same list as backend/app/service.py, whose answers testdata/target_url_vectors.json
 *  pins for both sides). */
const PRIVATE_V4: [number, number][] = [
  [0x00000000, 8], [0x0a000000, 8], [0x7f000000, 8], [0xa9fe0000, 16], [0xac100000, 12],
  [0xc0000000, 29], [0xc00000aa, 31], [0xc0000200, 24], [0xc0a80000, 16], [0xc6120000, 15],
  [0xc6336400, 24], [0xcb007100, 24], [0xf0000000, 4],
]

function isLocalV4(n: number): boolean {
  return PRIVATE_V4.some(([net, bits]) => n >>> (32 - bits) === net >>> (32 - bits))
}

/** `host` is the WHATWG-normalised IPv6 text without brackets (compressed, lower case). */
function isLocalV6(host: string): boolean {
  const [head, tail] = host.split('::')
  const h = head ? head.split(':') : []
  const t = tail === undefined ? [] : tail ? tail.split(':') : []
  const groups = (tail === undefined ? h : [...h, ...Array(8 - h.length - t.length).fill('0'), ...t])
    .map((g) => parseInt(g, 16))
  if (groups.length !== 8 || groups.some(Number.isNaN)) return true
  const first = groups[0]!
  if (groups.slice(0, 5).every((g) => g === 0) && groups[5] === 0xffff) {
    return isLocalV4(groups[6]! * 65536 + groups[7]!) // ::ffff:a.b.c.d is a.b.c.d
  }
  if (groups.slice(0, 7).every((g) => g === 0) && groups[7]! <= 1) return true // :: and ::1
  return (first & 0xfe00) === 0xfc00 || (first & 0xffc0) === 0xfe80
    || (first === 0x2001 && groups[1] === 0xdb8) || first === 0x2002
    || (first === 0x100 && groups.slice(1, 4).every((g) => g === 0))
}

/** Same rules as backend `service.validate_url` (the server stays the authority). */
export function validateUrl(url: string): string | undefined {
  if (!url) return 'URL is required'
  let u: URL
  try {
    // UTS46 deletes ZWNJ/ZWJ like the other ignorable code points (Python does, see
    // service._check_target_host) but Node's URL throws on them, so drop them from the authority.
    u = new URL(url.replace(/^([^:/?#]+:\/\/[^/?#]*)/, (m) => m.replace(/[\u200c\u200d]/g, '')))
    if ((u.protocol !== 'http:' && u.protocol !== 'https:') || !u.hostname) throw new Error()
  } catch {
    return 'not an http(s) URL'
  }
  // Raw netloc like Python's urlsplit (up to the first / ? #). A backslash is a slash to
  // browsers, so `paypal.com\@evil.example` shows one host and goes to another.
  const netloc = /^[^:/?#]+:\/\/([^/?#]*)/.exec(url)?.[1] ?? ''
  if (u.username || u.password || /[@\\]/.test(netloc)) return USERINFO_ERROR
  const host = u.hostname.replace(/\.$/, '')
  if (host === 'localhost' || host.endsWith('.localhost')) return LOCAL_ERROR
  if (host.startsWith('[')) {
    if (isLocalV6(host.slice(1, -1))) return LOCAL_ERROR
  } else if (/^\d+\.\d+\.\d+\.\d+$/.test(host)) {
    const [a, b, c, d] = host.split('.').map(Number) as [number, number, number, number]
    if (isLocalV4(((a * 256 + b) * 256 + c) * 256 + d)) return LOCAL_ERROR
  }
}

function validateAlias(alias: string): string | undefined {
  if (!alias) return
  if (!ALIAS_RE.test(alias)) return "alias must be 3-32 letters, digits, '-' or '_'"
  if (RESERVED.has(alias.toLowerCase())) return 'alias is reserved'
}

function validateDays(days: string): string | undefined {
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
