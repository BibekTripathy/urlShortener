/** Bulk creation helpers: CSV parsing, row validation and the results CSV. */

import { passwordProblem } from './linkLimits'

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
  /** Optional link password (no source sets it yet). Empty or absent = none; never trimmed. */
  password?: string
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

/** The ONE list of address ranges refused as link targets: identical to LOCAL_V4 / LOCAL_V6 in
 *  backend/app/service.py; testdata/target_url_vectors.json pins every range edge for both. */
const LOCAL_V4 = [
  '0.0.0.0/8', '10.0.0.0/8', '127.0.0.0/8', '169.254.0.0/16', '172.16.0.0/12',
  '192.0.0.0/24', '192.0.2.0/24', '192.168.0.0/16', '198.18.0.0/15', '198.51.100.0/24',
  '203.0.113.0/24', '240.0.0.0/4',
]
const LOCAL_V6 = [
  '::/128', '::1/128', 'fc00::/7', 'fe80::/10', '2001:db8::/32', '2002::/16', '100::/64',
  '64:ff9b:1::/48',
]
/** IPv6 prefixes that carry an IPv4 address in their last 32 bits: classify that address instead. */
const EMBEDS_V4 = ['::/96', '::ffff:0:0/96', '::ffff:0:0:0/96', '64:ff9b::/96']

/** WHATWG-normalised IPv6 text (no brackets, compressed, lower case) to a 128-bit number. */
function v6ToBigInt(host: string): bigint | undefined {
  const [head, tail] = host.split('::')
  const h = head ? head.split(':') : []
  const t = tail === undefined ? [] : tail ? tail.split(':') : []
  const groups = tail === undefined ? h : [...h, ...Array(Math.max(0, 8 - h.length - t.length)).fill('0'), ...t]
  if (groups.length !== 8 || groups.some((g) => !/^[0-9a-f]{1,4}$/i.test(g))) return undefined
  return groups.reduce((acc, g) => (acc << 16n) | BigInt(parseInt(g, 16)), 0n)
}

function inNet(value: bigint, bits: number, cidr: string): boolean {
  const [addr, len] = cidr.split('/') as [string, string]
  const net = addr.includes(':')
    ? v6ToBigInt(addr)!
    : addr.split('.').reduce((acc, p) => (acc << 8n) | BigInt(p), 0n)
  const shift = BigInt(bits - Number(len))
  return value >> shift === net >> shift
}

function isLocalV4(n: bigint): boolean {
  return LOCAL_V4.some((c) => inNet(n, 32, c))
}

function isLocalV6(host: string): boolean {
  const n = v6ToBigInt(host)
  if (n === undefined || LOCAL_V6.some((c) => inNet(n, 128, c))) return true
  return EMBEDS_V4.some((c) => inNet(n, 128, c)) && isLocalV4(n & 0xffffffffn)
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
  if (u.username || u.password || netloc.includes('@')) return USERINFO_ERROR
  if (netloc.includes('\\')) return 'not an http(s) URL'
  const host = u.hostname.replace(/\.$/, '')
  if (host === 'localhost' || host.endsWith('.localhost')) return LOCAL_ERROR
  if (host.startsWith('[')) {
    if (isLocalV6(host.slice(1, -1))) return LOCAL_ERROR
  } else if (/^\d+\.\d+\.\d+\.\d+$/.test(host)) {
    const [a, b, c, d] = host.split('.').map(Number) as [number, number, number, number]
    if (isLocalV4(BigInt(((a * 256 + b) * 256 + c) * 256 + d))) return LOCAL_ERROR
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

function validatePassword(password: string | undefined): string | undefined {
  return password ? (passwordProblem(password) ?? undefined) : undefined
}

/** Flags every problem the server would reject, plus repeated aliases and the 100 limit. */
export function checkRows(rows: BulkRow[]): CheckedRow[] {
  const seen = new Set<string>()
  let valid = 0
  return rows.map((row) => {
    const errors = [validateUrl(row.url), validateAlias(row.alias), validateDays(row.days), validatePassword(row.password)]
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
