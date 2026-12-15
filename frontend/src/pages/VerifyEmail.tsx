import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { verifyEmail } from '../api-account'
import { useAuth } from '../useAuth'
import { useUrlToken } from '../useUrlToken'
import { errorText } from '../errorText'

type Phase = 'working' | 'done' | 'failed'

// The emailed link opens this page and the page POSTs the token. It is deliberately not a
// GET to the API: mail scanners and link previews prefetch GET links and would use the token up.
export default function VerifyEmail() {
  const token = useUrlToken()
  const { refresh } = useAuth()
  const [phase, setPhase] = useState<Phase>(token ? 'working' : 'failed')
  const [message, setMessage] = useState(token ? '' : 'This link is missing its token.')
  // React StrictMode runs effects twice in development; a second POST would hit the
  // already-used token and show a false failure.
  const started = useRef(false)

  useEffect(() => {
    if (!token || started.current) return
    started.current = true
    verifyEmail(token).then(
      () => { setPhase('done'); void refresh().catch(() => undefined) },
      (e: unknown) => {
        setPhase('failed')
        setMessage(errorText(e, 'Something went wrong.'))
      },
    )
  }, [token, refresh])

  return (
    <section className="auth">
      <h1>Verify email</h1>
      <div className="card stack">
        {phase === 'working' && <p role="status">Verifying your email address…</p>}
        {phase === 'done' && (
          <>
            <p role="status">Your email address is verified.</p>
            <Link to="/app/dashboard">Go to your links</Link>
          </>
        )}
        {phase === 'failed' && (
          <>
            <p role="alert" className="error">{message}</p>
            <p className="hint">
              Links work once and expire after 24 hours. Log in and use “Resend email” in the
              banner to get a new one.
            </p>
            <Link to="/app/login">Log in</Link>
          </>
        )}
      </div>
    </section>
  )
}
