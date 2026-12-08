import { Navigate, useLocation } from 'react-router'
import { useAuth } from '../useAuth'

// Placeholder (M8 foundation): agent D builds the abuse-report queue here. The login guard
// matches the other private pages; the API itself enforces admin-only.
export default function AdminReports() {
  const { user } = useAuth()
  const location = useLocation()
  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (!user) return <Navigate to="/app/login" replace state={{ from: location.pathname, expired: true }} />
  return (
    <section>
      <h1>Abuse reports</h1>
    </section>
  )
}
