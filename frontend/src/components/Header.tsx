import { Link, NavLink, useNavigate } from 'react-router'
import { useAuth } from '../useAuth'

export function Header() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()

  const signOut = async () => {
    await logout().catch(() => undefined)
    navigate('/app/login', { state: { loggedOut: true } })
  }

  return (
    <header>
      <div className="topbar">
        <h1><Link to="/">shrt</Link></h1>
        {user === undefined ? null : user ? (
          <nav aria-label="Account" className="account">
            <NavLink to="/app/dashboard">Dashboard</NavLink>
            <NavLink to="/app/bulk">Bulk</NavLink>
            <NavLink to="/app/domains">Domains</NavLink>
            <span className="email" data-testid="user-email">{user.email}</span>
            <button type="button" className="ghost" onClick={signOut}>Log out</button>
          </nav>
        ) : (
          <nav aria-label="Account" className="account">
            <NavLink to="/app/login">Log in</NavLink>
            <NavLink to="/app/register">Register</NavLink>
          </nav>
        )}
      </div>
      <p className="sub">Short links, fast redirects.</p>
    </header>
  )
}
