import { Navigate, useLocation } from 'react-router'
import ApiKeysSection from '../components/settings/ApiKeysSection'
import SecuritySection from '../components/settings/SecuritySection'
import { useAuth } from '../useAuth'

// Fixed shell: each section lives in its own file so the agents that own them never need to
// touch this one.
export default function Settings() {
  const { user } = useAuth()
  const location = useLocation()
  if (user === undefined) return <p className="hint" role="status">Loading…</p>
  if (!user) return <Navigate to="/app/login" replace state={{ from: location.pathname, expired: true }} />
  return (
    <section>
      <h1>Settings</h1>
      <SecuritySection />
      <ApiKeysSection />
    </section>
  )
}
