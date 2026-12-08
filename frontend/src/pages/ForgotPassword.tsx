import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { forgotPassword } from '../api-account'
import { validateEmail } from '../validation'

export default function ForgotPassword() {
  const [email, setEmail] = useState('')
  const [fieldError, setFieldError] = useState<string | undefined>()
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [sent, setSent] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    const problem = validateEmail(email)
    setFieldError(problem)
    if (problem) return
    setBusy(true)
    try {
      await forgotPassword(email.trim())
      setSent(true)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="auth">
      <h1>Forgot password</h1>
      {sent ? (
        // The server answers the same way for unknown addresses, so this wording must not
        // promise that an account exists.
        <p role="status" className="notice">
          If an account exists for {email.trim()}, a reset link is on its way. It works once and
          expires in 30 minutes.
        </p>
      ) : (
        <form onSubmit={submit} className="card stack" noValidate>
          <label>
            Email
            <input type="email" autoComplete="email" value={email} autoFocus
              onChange={(e) => setEmail(e.target.value)}
              aria-invalid={!!fieldError} aria-describedby={fieldError ? 'email-err' : undefined} />
          </label>
          {fieldError && <p id="email-err" className="error field">{fieldError}</p>}
          <button type="submit" disabled={busy}>{busy ? 'Sending…' : 'Send reset link'}</button>
          {error && <p role="alert" className="error">{error}</p>}
        </form>
      )}
      <p className="hint"><Link to="/app/login">Back to log in</Link></p>
    </section>
  )
}
