import { useState } from 'react'
import { Link, Navigate, useLocation } from 'react-router'
import { ApiError } from '../api'
import { useAuth } from '../useAuth'
import { AuthForm } from '../components/AuthForm'
import { validateLogin } from '../validation'

interface LoginState { from?: string; expired?: boolean; loggedOut?: boolean }

export default function Login() {
  const { user, login } = useAuth()
  // Success message for the dashboard. Set before the API call: logging in updates the
  // auth state, and the redirect below then carries it (a navigate() after `await`
  // would lose the race against this re-render).
  const [flash, setFlash] = useState<string | undefined>()
  const state = (useLocation().state ?? {}) as LoginState
  const target = state.from && state.from.startsWith('/app/') && state.from !== '/app/login'
    ? state.from : '/app/dashboard'

  if (user) return <Navigate to={flash ? target : '/app/dashboard'} replace state={{ flash }} />

  const onSubmit = async (email: string, password: string) => {
    try {
      setFlash(`Logged in as ${email.toLowerCase()}.`)
      await login({ email, password })
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) throw new Error('Invalid email or password.')
      throw e
    }
  }

  const notice = state.expired
    ? <p role="status" className="notice">Please log in to continue.</p>
    : state.loggedOut
      ? <p role="status" className="notice">You have been logged out.</p>
      : null

  return (
    <AuthForm title="Log in" submitLabel="Log in" busyLabel="Logging in…"
      validate={(e, p) => validateLogin(e, p)} onSubmit={onSubmit} notice={notice}
      footer={<>No account yet? <Link to="/app/register">Register</Link></>} />
  )
}
