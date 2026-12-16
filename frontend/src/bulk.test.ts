import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { RESERVED_ALIASES, checkRows, csvCell, parseCsv, rowsFromCsv, rowsFromPaste, toCsv, validateUrl } from './bulk'

describe('parseCsv', () => {
  it('splits plain records with LF and CRLF', () => {
    expect(parseCsv('a,b,c\r\nd,e\nf')).toEqual([['a', 'b', 'c'], ['d', 'e'], ['f']])
  })

  it('handles quoted fields with commas, escaped quotes and newlines', () => {
    expect(parseCsv('"https://e.x/?q=a,b","say ""hi""",3\n"multi\nline",x\n')).toEqual([
      ['https://e.x/?q=a,b', 'say "hi"', '3'],
      ['multi\nline', 'x'],
    ])
  })

  it('skips blank lines and a BOM, keeps empty fields', () => {
    expect(parseCsv('﻿a,,c\n\n  \r\n,b\n')).toEqual([['a', '', 'c'], ['', 'b']])
  })
})

describe('rowsFromCsv', () => {
  it('drops a header row and ignores extra columns', () => {
    const rows = rowsFromCsv('URL,alias,expires_in_days,note\nhttps://a.x, my-a ,7,ignored\nhttps://b.x\n')
    expect(rows).toEqual([
      { line: 1, url: 'https://a.x', alias: 'my-a', days: '7' },
      { line: 2, url: 'https://b.x', alias: '', days: '' },
    ])
  })

  it('treats the first row as data when it is not a header', () => {
    expect(rowsFromCsv('https://a.x,abc\n').map((r) => r.url)).toEqual(['https://a.x'])
  })
})

describe('rowsFromPaste', () => {
  it('takes one URL per line and skips blanks', () => {
    expect(rowsFromPaste(' https://a.x \n\n\r\nhttps://b.x\r\n')).toEqual([
      { line: 1, url: 'https://a.x', alias: '', days: '' },
      { line: 2, url: 'https://b.x', alias: '', days: '' },
    ])
  })
})

describe('checkRows', () => {
  it('flags bad URLs, aliases, days, repeats and the 100 limit', () => {
    const row = (url: string, alias = '', days = '') => ({ line: 0, url, alias, days })
    const checked = checkRows([
      row('https://ok.x'),
      row('ftp://nope.x'),
      row('not a url'),
      row('https://a.x', 'a!'),
      row('https://a.x', 'api'),
      row('https://a.x', 'dup'),
      row('https://a.x', 'dup'),
      row('https://a.x', '', '0'),
      row('https://a.x', '', '1.5'),
      row('https://a.x', '', '3651'),
      row('https://a.x', '', '30'),
    ])
    expect(checked.map((r) => r.errors.join('; '))).toEqual([
      '',
      'not an http(s) URL',
      'not an http(s) URL',
      "alias must be 3-32 letters, digits, '-' or '_'",
      'alias is reserved',
      '',
      'alias repeated in this batch',
      'days must be a whole number 1-3650',
      'days must be a whole number 1-3650',
      'days must be a whole number 1-3650',
      '',
    ])
    const many = checkRows(Array.from({ length: 102 }, (_, i) => row(`https://e.x/${i}`)))
    expect(many.filter((r) => !r.errors.length)).toHaveLength(100)
    expect(many[100].errors).toEqual(['over the 100-link limit'])
  })
})

describe('reserved aliases', () => {
  it('flags metrics (nginx has an exact /metrics location), in any case', () => {
    const row = (alias: string) => ({ line: 0, url: 'https://a.x', alias, days: '' })
    const checked = checkRows([row('metrics'), row('METRICS')])
    expect(checked.map((r) => r.errors)).toEqual([['alias is reserved'], ['alias is reserved']])
  })

  it("matches the backend's reserved aliases (testdata/reserved_aliases.json)", () => {
    const shared = JSON.parse(readFileSync(resolve(__dirname, '../../testdata/reserved_aliases.json'), 'utf8'))
    expect(RESERVED_ALIASES).toEqual(shared.reserved)
  })
})

describe('target URLs (testdata/target_url_vectors.json)', () => {
  const vectors: { url: string; ok: boolean; reason?: string }[] = JSON.parse(
    readFileSync(resolve(__dirname, '../../testdata/target_url_vectors.json'), 'utf8'),
  ).vectors
  const messages: Record<string, string> = {
    userinfo: 'url must not contain a username or password',
    local: 'url must not point to a local or private address',
    invalid: 'not an http(s) URL',
  }

  it('has vectors for every reason', () => {
    expect(vectors.length).toBeGreaterThanOrEqual(40)
    expect(new Set(vectors.map((v) => v.reason))).toEqual(new Set([undefined, ...Object.keys(messages)]))
  })

  it.each(vectors.map((v) => [v.url, v] as const))('%s', (_url, v) => {
    expect(validateUrl(v.url)).toBe(v.ok ? undefined : messages[v.reason!])
  })

  it('shows the error in the preview', () => {
    const checked = checkRows([{ line: 1, url: 'https://paypal.com@evil.example', alias: '', days: '' }])
    expect(checked[0]!.errors).toEqual(['url must not contain a username or password'])
  })
})

describe('row passwords', () => {
  const row = (password?: string) => ({ line: 1, url: 'https://a.example/', alias: '', days: '', password })
  const message = 'Password must be 8–128 characters.'

  it('flags a 7-character password', () => {
    expect(checkRows([row('abcdefg')])[0]!.errors).toEqual([message])
  })

  it('accepts 8 characters, and no password at all', () => {
    expect(checkRows([row('abcdefgh'), row(''), row(undefined)]).map((r) => r.errors)).toEqual([[], [], []])
  })

  it('counts spaces and does not trim', () => {
    expect(checkRows([row('       a')])[0]!.errors).toEqual([]) // 7 spaces + a
    expect(checkRows([row('        ')])[0]!.errors).toEqual([]) // 8 spaces
    expect(checkRows([row('abc   ')])[0]!.errors).toEqual([message])
  })

  it('counts code points and flags more than 128', () => {
    expect(checkRows([row('🔑'.repeat(7))])[0]!.errors).toEqual([message])
    expect(checkRows([row('🔑'.repeat(8))])[0]!.errors).toEqual([])
    expect(checkRows([row('x'.repeat(129))])[0]!.errors).toEqual([message])
  })
})

describe('results CSV', () => {
  it('guards formula cells and quotes', () => {
    expect(csvCell('=HYPERLINK("x")')).toBe(`"'=HYPERLINK(""x"")"`)
    expect(['+1', '-1', '@a', '\tx'].map(csvCell)).toEqual(["'+1", "'-1", "'@a", "'\tx"])
    expect(csvCell('\rx')).toBe(`"'\rx"`)
    expect(csvCell('a,b')).toBe('"a,b"')
    expect(csvCell(null)).toBe('')
    expect(csvCell(409)).toBe('409')
    expect(toCsv([['a', 'b'], ['-x', 'c"d']])).toBe(`a,b\r\n'-x,"c""d"\r\n`)
  })
})
