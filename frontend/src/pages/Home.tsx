import { Link as RouterLink, Navigate } from 'react-router'
import { useAuth } from '../useAuth'

// Logged in: the dashboard is home. Logged out: a small landing page.
export default function Home() {
  const { user } = useAuth()

  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (user) return <Navigate to="/app/dashboard" replace />

  return (
    <section className="landing" aria-label="Welcome">
      <h1>Short links, fast redirects.</h1>
      <p className="lede">Log in to shorten links and track their clicks.</p>
      <div className="cta">
        <RouterLink to="/app/login" className="btn">Log in</RouterLink>
        <RouterLink to="/app/register" className="btn ghost">Create account</RouterLink>
      </div>
      <p className="hint">
        Clicks are counted without IP addresses or cookies.{' '}
        <RouterLink to="/app/privacy">What we collect</RouterLink>
      </p>
    </section>
  )
}
