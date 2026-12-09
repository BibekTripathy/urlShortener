import { useState, type FormEvent } from 'react'
import { Link, Navigate, useLocation } from 'react-router'
import { ApiError } from '../api'
import { useAuth } from '../useAuth'
import { AuthForm } from '../components/AuthForm'
import { validateLogin } from '../validation'

interface LoginState { from?: string; expired?: boolean; loggedOut?: boolean }

export default function Login() {
  const { user, login, loginMfa } = useAuth()
  // Success message for the dashboard. Set before the API call: logging in updates the
  // auth state, and the redirect below then carries it (a navigate() after `await`
  // would lose the race against this re-render).
  const [flash, setFlash] = useState<string | undefined>()
  // Step two of a 2FA login: the server set a short-lived cookie, now it wants a code.
  const [needCode, setNeedCode] = useState(false)
  const state = (useLocation().state ?? {}) as LoginState
  const target = state.from && state.from.startsWith('/app/') && state.from !== '/app/login'
    ? state.from : '/app/dashboard'

  if (user) return <Navigate to={flash ? target : '/app/dashboard'} replace state={{ flash }} />

  const onSubmit = async (email: string, password: string) => {
    try {
      setFlash(`Logged in as ${email.toLowerCase()}.`)
      const signedIn = await login({ email, password })
      if (signedIn === null) setNeedCode(true)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) throw new Error('Invalid email or password.')
      throw e
    }
  }

  if (needCode) {
    return <MfaStep onSubmit={loginMfa} onRestart={() => setNeedCode(false)} />
  }

  const notice = state.expired
    ? <p role="status" className="notice">Please log in to continue.</p>
    : state.loggedOut
      ? <p role="status" className="notice">You have been logged out.</p>
      : null

  return (
    <AuthForm title="Log in" submitLabel="Log in" busyLabel="Logging in…"
      validate={(e, p) => validateLogin(e, p)} onSubmit={onSubmit} notice={notice}
      footer={<>
        No account yet? <Link to="/app/register">Register</Link>
        {' · '}<Link to="/app/forgot-password">Forgot password?</Link>
      </>} />
  )
}

function MfaStep({ onSubmit, onRestart }: {
  onSubmit: (code: string) => Promise<unknown>
  onRestart: () => void
}) {
  const [code, setCode] = useState('')
  const [recovery, setRecovery] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    if (!code.trim()) {
      setError(recovery ? 'Enter a recovery code.' : 'Enter the 6-digit code.')
      return
    }
    setBusy(true)
    try {
      await onSubmit(code.trim())
    } catch (err) {
      // "login expired": the 5-minute window passed, so the password step has to be redone.
      if (err instanceof ApiError && /expired/.test(err.message)) {
        onRestart()
        return
      }
      setError(err instanceof ApiError && err.status === 401
        ? 'Invalid code.' : err instanceof Error ? err.message : 'Something went wrong')
      setBusy(false)
    }
  }

  return (
    <section className="auth">
      <h1>Two-factor authentication</h1>
      <form onSubmit={submit} className="card stack" noValidate>
        <label>
          {recovery ? 'Recovery code' : 'Authenticator code'}
          <input value={code} autoFocus autoComplete="one-time-code" spellCheck={false}
            inputMode={recovery ? 'text' : 'numeric'}
            onChange={(e) => setCode(e.target.value)} />
        </label>
        <button type="submit" disabled={busy}>{busy ? 'Checking…' : 'Verify'}</button>
        {error && <p role="alert" className="error">{error}</p>}
      </form>
      <p className="hint">
        <button type="button" className="link" onClick={() => { setRecovery(!recovery); setCode('') }}>
          {recovery ? 'Use an authenticator code' : 'Use a recovery code'}
        </button>
        {' · '}
        <button type="button" className="link" onClick={onRestart}>Start over</button>
      </p>
    </section>
  )
}
