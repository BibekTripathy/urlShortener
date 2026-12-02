import { useState } from 'react'
import { Link as RouterLink } from 'react-router'
import type { Link } from '../api'
import { useAuth } from '../useAuth'
import { LinkList } from '../components/LinkList'
import { ShortenForm } from '../components/ShortenForm'

export default function Home() {
  const { user } = useAuth()
  // Links created in this visit; the full history lives on the dashboard.
  const [created, setCreated] = useState<Link[]>([])

  if (user === undefined) return <p className="hint" role="status">Loading…</p>

  if (!user) {
    return (
      <section className="card prompt">
        <p>Log in to shorten links and track their clicks.</p>
        <p className="row">
          <RouterLink to="/app/login" className="btn">Log in</RouterLink>
          <RouterLink to="/app/register" className="btn ghost">Create account</RouterLink>
        </p>
      </section>
    )
  }

  const add = (l: Link) => setCreated((prev) => [l, ...prev.filter((p) => p.code !== l.code)])

  return (
    <>
      <ShortenForm onCreated={add} />
      <LinkList links={created} title="Just created" />
      <p className="hint"><RouterLink to="/app/dashboard">All my links →</RouterLink></p>
    </>
  )
}
