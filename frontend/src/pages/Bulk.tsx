import { useEffect, useMemo, useState, type ChangeEvent } from 'react'
import { Navigate, useLocation } from 'react-router'
import { createLinksBulk, listDomains, type BulkItemResult } from '../api'
import { BULK_MAX, checkRows, rowsFromCsv, rowsFromPaste, toCsv, type BulkRow } from '../bulk'
import { saveBlob } from '../download'
import { useAuth } from '../useAuth'

interface DomainChoice { id: number; hostname: string }
interface Outcome { row: BulkRow; result: BulkItemResult }

export default function Bulk() {
  const { user } = useAuth()
  const location = useLocation()
  const [paste, setPaste] = useState('')
  // An uploaded CSV replaces the pasted text until it is cleared.
  const [csv, setCsv] = useState<{ name: string; rows: BulkRow[] } | null>(null)
  const [domains, setDomains] = useState<DomainChoice[]>([])
  const [domainId, setDomainId] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [outcomes, setOutcomes] = useState<Outcome[] | null>(null)

  useEffect(() => {
    if (!user) return
    let live = true
    listDomains().then(
      (d) => {
        if (!live) return
        setDomains([d.primary, ...d.items.filter((x) => x.verified)])
        setDomainId(d.primary.id)
      },
      () => { /* no picker: links go on the primary host */ },
    )
    return () => { live = false }
  }, [user])

  const rows = useMemo(() => checkRows(csv ? csv.rows : rowsFromPaste(paste)), [csv, paste])
  const valid = rows.filter((r) => !r.errors.length)

  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (!user) return <Navigate to="/app/login" replace state={{ from: location.pathname, expired: true }} />

  const onFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = '' // picking the same file again re-reads it
    if (!file) return
    setOutcomes(null)
    setCsv({ name: file.name, rows: rowsFromCsv(await file.text()) })
  }

  const submit = async () => {
    setError(null)
    setBusy(true)
    const primaryId = domains[0]?.id
    const domain = domainId !== null && domainId !== primaryId ? domainId : undefined
    try {
      const res = await createLinksBulk(valid.map((r) => ({
        url: r.url,
        alias: r.alias || undefined,
        expires_in_days: r.days ? Number(r.days) : undefined,
        domain_id: domain,
      })))
      setOutcomes(res.results.map((result) => ({ row: valid[result.index], result })))
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong')
    } finally {
      setBusy(false)
    }
  }

  const download = () => {
    if (!outcomes) return
    const csvText = toCsv([
      ['line', 'url', 'alias', 'expires_in_days', 'status', 'short_url', 'error'],
      ...outcomes.map(({ row, result }) => [
        row.line, row.url, row.alias, row.days, result.ok ? 'created' : result.error?.status ?? 'failed',
        result.link?.short_url ?? '', result.error?.detail ?? '',
      ]),
    ])
    saveBlob(new Blob([csvText], { type: 'text/csv;charset=utf-8' }), 'bulk-results.csv')
  }

  const created = outcomes?.filter((o) => o.result.ok).length ?? 0

  return (
    <section className="bulk">
      <div className="page-head"><h1>Bulk create</h1></div>
      <div className="card">
        {domains.length > 1 && (
          <label className="domain-pick">
            Domain
            <select value={domainId ?? ''} onChange={(e) => setDomainId(Number(e.target.value))}>
              {domains.map((d) => <option key={d.id} value={d.id}>{d.hostname}</option>)}
            </select>
          </label>
        )}
        {csv ? (
          <p className="hint">
            Using <strong>{csv.name}</strong> ({csv.rows.length} rows).{' '}
            <button type="button" className="link" onClick={() => { setCsv(null); setOutcomes(null) }}>
              Clear file
            </button>
          </p>
        ) : (
          <label>
            URLs, one per line
            <textarea rows={8} value={paste} placeholder={'https://example.com/one\nhttps://example.com/two'}
              onChange={(e) => { setPaste(e.target.value); setOutcomes(null) }} />
          </label>
        )}
        <label className="file">
          Or upload a CSV (<code>url[,alias,expires_in_days]</code>, header row optional)
          <input type="file" accept=".csv,text/csv" onChange={onFile} />
        </label>
      </div>

      {rows.length > 0 && !outcomes && (
        <>
          <p className="hint" role="status">
            {valid.length} of {rows.length} rows ready
            {rows.length > valid.length ? '; rows with problems are skipped' : ''}
            {valid.length >= BULK_MAX ? ` (max ${BULK_MAX} per batch)` : ''}.
          </p>
          <div className="table-wrap card"><table className="bulk-table" aria-label="Preview">
            <thead><tr><th>#</th><th>URL</th><th>Alias</th><th>Days</th><th>Check</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.line} className={r.errors.length ? 'bad' : undefined}>
                  <td>{r.line}</td><td className="url">{r.url}</td><td>{r.alias}</td><td>{r.days}</td>
                  <td>{r.errors.length ? <span className="error">{r.errors.join('; ')}</span> : 'OK'}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
          <button type="button" onClick={submit} disabled={busy || valid.length === 0}>
            {busy ? 'Creating…' : `Create ${valid.length} link${valid.length === 1 ? '' : 's'}`}
          </button>
        </>
      )}

      {error && <p role="alert" className="error">{error}</p>}

      {outcomes && (
        <>
          <p role="status" className="notice">
            Created {created} of {outcomes.length} links.
          </p>
          <div className="table-wrap card"><table className="bulk-table" aria-label="Results">
            <thead><tr><th>#</th><th>URL</th><th>Result</th></tr></thead>
            <tbody>
              {outcomes.map(({ row, result }) => (
                <tr key={row.line} className={result.ok ? undefined : 'bad'}>
                  <td>{row.line}</td><td className="url">{row.url}</td>
                  <td>
                    {result.ok && result.link
                      ? <a href={result.link.short_url} target="_blank" rel="noreferrer">{result.link.short_url}</a>
                      : <span className="error">{result.error?.status}: {result.error?.detail}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
          <div className="row">
            <button type="button" onClick={download}>Download results CSV</button>
            <button type="button" className="ghost" onClick={() => setOutcomes(null)}>Back to preview</button>
          </div>
        </>
      )}
    </section>
  )
}
