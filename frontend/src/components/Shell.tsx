import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, NavLink, useLocation, useNavigate } from 'react-router'
import { useAuth } from '../useAuth'
import { ThemeSwitch } from './ThemeSwitch'
import VerifyBanner from './VerifyBanner'

const NAV = [
  { to: '/app/dashboard', label: 'Links', owns: (p: string) => p === '/app/dashboard' || p.startsWith('/app/links/') },
  { to: '/app/bulk', label: 'Bulk', owns: (p: string) => p === '/app/bulk' },
  { to: '/app/domains', label: 'Domains', owns: (p: string) => p === '/app/domains' },
  { to: '/app/settings', label: 'Settings', owns: (p: string) => p === '/app/settings' },
]
// Admins only; the API enforces the role, this just hides a dead link.
const ADMIN_NAV = { to: '/app/admin/reports', label: 'Admin', owns: (p: string) => p.startsWith('/app/admin/') }

// Page chrome. Logged in: sidebar (top bar with a menu button below 768px). Logged out:
// a slim public top bar. The <main> element sits at the same position in both layouts so
// a page keeps its state when the session appears (e.g. the login flash message).
export function Shell({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth()
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const [menuOpen, setMenuOpen] = useState(false)

  // Once the session is gone, land on the login page with the "logged out" notice. Done in
  // an effect so it runs after the current page's own "not logged in" redirect (child effects
  // run first), whose "please log in" message would otherwise win.
  const leaving = useRef(false)
  useEffect(() => {
    if (leaving.current && user === null) {
      leaving.current = false
      navigate('/app/login', { replace: true, state: { loggedOut: true } })
    }
  }, [user, navigate])

  const signOut = async () => {
    setMenuOpen(false)
    leaving.current = true
    await logout().catch(() => undefined)
  }

  return (
    <div className={user ? 'shell app' : 'shell public'}>
      {user ? (
        <div className="mobilebar">
          <Link to="/app/dashboard" className="brand">shrt</Link>
          <button type="button" className="ghost menu-btn" aria-expanded={menuOpen}
            aria-controls="sidebar" onClick={() => setMenuOpen((o) => !o)}>
            {menuOpen ? 'Close' : 'Menu'}
          </button>
        </div>
      ) : (
        <header className="pubbar">
          <Link to="/" className="brand">shrt</Link>
          <div className="pubtools">
            <ThemeSwitch />
            {user === null && (
              <nav aria-label="Account" className="pubnav">
                <NavLink to="/app/login">Log in</NavLink>
                <NavLink to="/app/register">Register</NavLink>
              </nav>
            )}
          </div>
        </header>
      )}

      {user ? (
        <aside id="sidebar" className={menuOpen ? 'sidebar open' : 'sidebar'}>
          <Link to="/app/dashboard" className="brand">shrt</Link>
          <nav aria-label="Main" className="sidenav">
            {(user.is_admin ? [...NAV, ADMIN_NAV] : NAV).map((n) => (
              <Link key={n.to} to={n.to} aria-current={n.owns(pathname) ? 'page' : undefined}
                onClick={() => setMenuOpen(false)}>{n.label}</Link>
            ))}
          </nav>
          <div className="sidebar-foot">
            <span className="email" data-testid="user-email" title={user.email}>{user.email}</span>
            <ThemeSwitch />
            <button type="button" className="ghost" onClick={signOut}>Log out</button>
            <a href="/docs" className="api-link">API docs</a>
            <Link to="/app/privacy" className="api-link">Privacy</Link>
          </div>
        </aside>
      ) : null}

      <main className="content">
        {user ? <VerifyBanner /> : null}
        {children}
      </main>

      {user ? null : <footer className="pubfoot"><a href="/docs">API</a> · <Link to="/app/privacy">Privacy</Link></footer>}
    </div>
  )
}
