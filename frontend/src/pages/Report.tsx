import { useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router'
import {
  REPORT_CATEGORIES, REPORT_DETAILS_MAX, submitReport, type ReportCategory,
} from '../api-admin'
import { ApiError } from '../api'
import './Moderation.css'

const LABELS: Record<ReportCategory, string> = {
  phishing: 'Phishing or scam',
  malware: 'Malware',
  spam: 'Spam',
  illegal: 'Illegal content',
  other: 'Something else',
}

/**
 * Public on purpose: anyone who lands on a short link can report it without an account. The
 * 403 "disabled" page and the password page link here with `?url=` filled in.
 *
 * The result is the same "thanks" whether the link exists, was already reported or is not
 * ours at all: the server never says, so this form cannot be used to probe for codes.
 */
export default function Report() {
  const [params] = useSearchParams()
  const [shortUrl, setShortUrl] = useState(params.get('url') ?? '')
  const [category, setCategory] = useState<ReportCategory>('phishing')
  const [details, setDetails] = useState('')
  const [email, setEmail] = useState('')
  const [website, setWebsite] = useState('') // honeypot
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    setBusy(true)
    try {
      await submitReport({
        short_url: shortUrl.trim(), category, details,
        reporter_email: email.trim() || null, website,
      })
      setDone(true)
    } catch (err) {
      setError(err instanceof ApiError && err.status === 429
        ? 'Too many reports from your network. Please try again later.'
        : (err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (done) {
    return (
      <section className="report">
        <h1>Report a link</h1>
        <p className="notice" role="status">Thanks, we will review it.</p>
      </section>
    )
  }

  return (
    <section className="report">
      <h1>Report a link</h1>
      <p className="hint">
        Tell us about a short link that is being used for abuse. Reports are reviewed by a person,
        and nothing happens to a link until then.
      </p>
      <form className="card stack" onSubmit={submit}>
        <label htmlFor="report-url">Short link</label>
        <input id="report-url" type="url" required placeholder="https://…/abc123"
          value={shortUrl} onChange={(e) => setShortUrl(e.target.value)} />

        <label htmlFor="report-category">What is wrong with it?</label>
        <select id="report-category" value={category}
          onChange={(e) => setCategory(e.target.value as ReportCategory)}>
          {REPORT_CATEGORIES.map((c) => <option key={c} value={c}>{LABELS[c]}</option>)}
        </select>

        <label htmlFor="report-details">Details (optional)</label>
        <textarea id="report-details" rows={4} maxLength={REPORT_DETAILS_MAX} value={details}
          onChange={(e) => setDetails(e.target.value)} />
        <span className="hint" aria-live="polite">{details.length}/{REPORT_DETAILS_MAX}</span>

        <label htmlFor="report-email">Your email (optional, only if you want us to follow up)</label>
        <input id="report-email" type="email" autoComplete="email" value={email}
          onChange={(e) => setEmail(e.target.value)} />

        {/* Honeypot: invisible and unreachable for people, tempting for form-filling bots. */}
        <div className="hp" aria-hidden="true">
          <input name="website" type="text" tabIndex={-1} autoComplete="off" value={website}
            onChange={(e) => setWebsite(e.target.value)} />
        </div>

        {error && <p className="error" role="alert">{error}</p>}
        <button type="submit" disabled={busy}>{busy ? 'Sending…' : 'Send report'}</button>
      </form>
    </section>
  )
}
