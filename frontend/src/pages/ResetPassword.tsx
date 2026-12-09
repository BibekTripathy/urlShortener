import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { resetPassword } from '../api-account'
import { useUrlToken } from '../useUrlToken'
import { PASSWORD_MAX, PASSWORD_MIN } from '../validation'

export default function ResetPassword() {
  const token = useUrlToken()
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [fieldError, setFieldError] = useState<string | undefined>()
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    const problem = password.length < PASSWORD_MIN || password.length > PASSWORD_MAX
      ? `Password must be ${PASSWORD_MIN}–${PASSWORD_MAX} characters.`
      : confirm !== password ? 'Passwords do not match.' : undefined
    setFieldError(problem)
    if (problem || !token) return
    setBusy(true)
    try {
      await resetPassword(token, password)
      setDone(true)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="auth">
      <h1>Reset password</h1>
      {done ? (
        <>
          <p role="status" className="notice">
            Your password was changed and every other session was logged out.
          </p>
          <p className="hint"><Link to="/app/login">Log in with the new password</Link></p>
        </>
      ) : !token ? (
        <p role="alert" className="error">
          This link is missing its token. <Link to="/app/forgot-password">Request a new one</Link>.
        </p>
      ) : (
        <>
          <form onSubmit={submit} className="card stack" noValidate>
            <label>
              New password
              <input type="password" autoComplete="new-password" value={password} autoFocus
                onChange={(e) => setPassword(e.target.value)} aria-invalid={!!fieldError} />
            </label>
            <label>
              Confirm new password
              <input type="password" autoComplete="new-password" value={confirm}
                onChange={(e) => setConfirm(e.target.value)} aria-invalid={!!fieldError} />
            </label>
            {fieldError && <p role="alert" className="error field">{fieldError}</p>}
            <button type="submit" disabled={busy}>{busy ? 'Saving…' : 'Set new password'}</button>
            {error && (
              <p role="alert" className="error">
                {error}. <Link to="/app/forgot-password">Request a new link</Link>
              </p>
            )}
          </form>
          <p className="hint">Two-factor authentication still applies when you log in.</p>
        </>
      )}
    </section>
  )
}
