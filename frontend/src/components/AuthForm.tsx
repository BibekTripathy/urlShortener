import { useState, type FormEvent, type ReactNode } from 'react'
import type { FieldErrors } from '../validation'

interface Props {
  title: string
  submitLabel: string
  busyLabel: string
  withConfirm?: boolean
  validate: (email: string, password: string, confirm: string) => FieldErrors
  onSubmit: (email: string, password: string) => Promise<void>
  notice?: ReactNode
  footer: ReactNode
}

// Shared email/password form for the login and register pages: client-side
// validation first, then the API call; any server error is shown in an alert.
export function AuthForm({ title, submitLabel, busyLabel, withConfirm, validate, onSubmit, notice, footer }: Props) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [errors, setErrors] = useState<FieldErrors>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    const found = validate(email, password, withConfirm ? confirm : password)
    setErrors(found)
    if (Object.keys(found).length > 0) return
    setBusy(true)
    try {
      await onSubmit(email.trim(), password)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong')
      setBusy(false)
    }
  }

  return (
    <section className="auth">
      <h1>{title}</h1>
      {notice}
      <form onSubmit={submit} className="card stack" noValidate>
        <label>
          Email
          <input type="email" autoComplete="email" value={email} autoFocus
            onChange={(e) => setEmail(e.target.value)}
            aria-invalid={!!errors.email} aria-describedby={errors.email ? 'email-err' : undefined} />
        </label>
        {errors.email && <p id="email-err" className="error field">{errors.email}</p>}
        <label>
          Password
          <input type="password" value={password}
            autoComplete={withConfirm ? 'new-password' : 'current-password'}
            onChange={(e) => setPassword(e.target.value)}
            aria-invalid={!!errors.password} aria-describedby={errors.password ? 'password-err' : undefined} />
        </label>
        {errors.password && <p id="password-err" className="error field">{errors.password}</p>}
        {withConfirm && (
          <>
            <label>
              Confirm password
              <input type="password" autoComplete="new-password" value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                aria-invalid={!!errors.confirm} aria-describedby={errors.confirm ? 'confirm-err' : undefined} />
            </label>
            {errors.confirm && <p id="confirm-err" className="error field">{errors.confirm}</p>}
          </>
        )}
        <button type="submit" disabled={busy}>{busy ? busyLabel : submitLabel}</button>
        {error && <p role="alert" className="error">{error}</p>}
      </form>
      <p className="hint">{footer}</p>
    </section>
  )
}
